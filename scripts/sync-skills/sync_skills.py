#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sync_skills.py — 自动同步 skills.json + 全入口软连接(Junction)治理 + rules/agents单点挂载 + Codex TOML自动转写 + 根文档Hardlink

用法：
    <PYTHON> scripts\\sync-skills\\sync_skills.py [--dry-run] [--yes]
    <PYTHON> scripts\\sync-skills\\sync_skills.py --check   # 只读校验：有漂移 exit 1，干净 exit 0

核心架构（单点维护，杜绝副本漂移）：
    1. 权威源：
       - skills:  {项目根}/.agents/skills/
       - rules:   {项目根}/.agents/rules/
       - agents:  {项目根}/.agents/agents/
       - config:  {项目根}/AGENTS.md
    2. 全入口 Junction 治理：
       - skills: .claude / .codex 全部 Junction 指向 .agents/skills
       - rules:  .claude / .codex 全部 Junction 指向 .agents/rules
       - agents: .claude 全部 Junction 指向 .agents/agents
    3. Codex 规范自动转写：
       - Codex 官方规范只认 .toml 格式：脚本自动将 .agents/agents/*.md 转换为 .codex/agents/*.toml
    4. 根文档与索引 Hardlink 治理：
       - CLAUDE.md 与 AGENTS.md 内容一致（能硬链接则硬链接；clone/解压后按内容一致校验）
       - .claude/skills.json 硬链接至 .agents/skills.json（客户端存在时）
    5. 关联项目自动同步
"""
import json
import ntpath
import os
import re
import subprocess
import sys
try:
    import ctypes
    from ctypes import wintypes
except Exception:  # noqa: BLE001 — 非 Windows 平台无 wintypes，走 POSIX 分支
    ctypes = None
    wintypes = None

# 兼容 Windows 默认 GBK 终端编码输出 Emoji
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if sys.stderr and hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')

# 项目根 = 脚本所在目录的上上级（scripts/sync-skills/ → 项目根）
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(os.path.dirname(SCRIPT_DIR))

# 客户端入口列表（仅通用客户端；各项目按需增删）
SKILLS_JUNCTION_ENTRIES = ['.claude', '.codex']
RULES_JUNCTION_ENTRIES  = ['.claude', '.codex']
AGENTS_JUNCTION_ENTRIES = ['.claude']

# 需要同步"当前可用 Skill"列表的文档
DOCS = ['AGENTS.md', 'CLAUDE.md']
DOC_LIST_PREFIX = '- 当前可用 Skill（完整清单以 `.agents/skills/` 目录为准）：'

# 每个项目各自独立维护其 .agents/skills/
# 2026-10-31 注：PROJECT_TRUTH_MAP 当前为空（「关联项目自动同步」未启用，
# TRUTH_DEPENDENTS 因此恒空）；如需跨项目共享真身，在此登记 {项目名: 真身目录}。
PROJECT_TRUTH_MAP = {}
KNOWN_PROJECTS = {
    os.path.basename(PROJECT_ROOT): PROJECT_ROOT,
}

TRUTH_DEPENDENTS = {}
for _dep_name, _truth in PROJECT_TRUTH_MAP.items():
    _dep_root = KNOWN_PROJECTS.get(_dep_name)
    if _dep_root:
        TRUTH_DEPENDENTS.setdefault(os.path.normpath(_truth), []).append(os.path.normpath(_dep_root))


def get_truth_dir(root: str) -> str:
    proj_name = os.path.basename(root)
    if proj_name in PROJECT_TRUTH_MAP:
        return PROJECT_TRUTH_MAP[proj_name]
    return os.path.join(root, '.agents', 'skills')


def extract_description(skill_dir: str) -> str:
    skill_md = os.path.join(skill_dir, 'SKILL.md')
    if not os.path.isfile(skill_md):
        return ''
    try:
        with open(skill_md, 'r', encoding='utf-8') as f:
            lines = f.read().split('\n')
        in_fm = False
        for line in lines:
            stripped = line.strip()
            if stripped == '---':
                in_fm = not in_fm
                continue
            if in_fm and stripped.startswith('description:'):
                return stripped[len('description:'):].strip().strip('"').strip("'")
    except Exception as e:
        sys.stderr.write(f"⚠️ 读取 {skill_dir}/SKILL.md 异常: {e}\n")
    return ''


def has_scripts(skill_dir: str) -> bool:
    return os.path.isdir(os.path.join(skill_dir, 'scripts'))


def get_win32_file_info(path: str):
    if not os.path.lexists(path):
        return None
    # 非 Windows：用标准库 st_ino / st_nlink，避免 ctypes.windll 在 macOS/Linux 上 AttributeError。
    if sys.platform != "win32" or ctypes is None:
        try:
            st = os.stat(path)
            return {'index': st.st_ino, 'links': st.st_nlink, 'is_reparse': os.path.islink(path)}
        except OSError:
            return None
    kernel32 = ctypes.windll.kernel32
    class BY_HANDLE(ctypes.Structure):
        _fields_ = [
            ('attrs', wintypes.DWORD), ('ct', wintypes.FILETIME), ('at', wintypes.FILETIME), ('wt', wintypes.FILETIME),
            ('vol', wintypes.DWORD), ('szh', wintypes.DWORD), ('szl', wintypes.DWORD),
            ('links', wintypes.DWORD), ('idxh', wintypes.DWORD), ('idxl', wintypes.DWORD)
        ]
    h = kernel32.CreateFileW(path, 0x80000000, 7, None, 3, 0x02000000, None)
    if h == -1:
        return None
    info = BY_HANDLE()
    kernel32.GetFileInformationByHandle(h, ctypes.byref(info))
    kernel32.CloseHandle(h)
    return {'index': (info.idxh << 32) | info.idxl, 'links': info.links, 'is_reparse': bool(info.attrs & 0x400)}


def is_junction(path: str) -> bool:
    if not os.path.lexists(path):
        return False
    if sys.platform != "win32":
        return os.path.islink(path)
    try:
        attrs = os.lstat(path).st_file_attributes
        return bool(attrs & 0x400)
    except Exception:
        return False


def normalize_link_path(path: str) -> str:
    """把 Junction 目标路径规范化为可直接比较的形式。

    去掉 Windows 扩展前缀（\\\\?\\ 与 \\??\\），统一分隔符与大小写。
    只做全等比较，不做前缀/后缀包含判断——旧实现用 endswith 且区分大小写，
    会把 .agents/skills-old 这类兄弟目录误判为指向正确。
    """
    p = path
    is_win_path = False
    for prefix in ('\\\\?\\', '\\??\\'):
        if p.startswith(prefix):
            p = p[len(prefix):]
            is_win_path = True
            break
    if is_win_path or (len(p) >= 2 and p[1] == ':' and p[0].isalpha()):
        return ntpath.normcase(ntpath.normpath(p))
    return os.path.normcase(os.path.normpath(p))


def create_junction(link: str, target: str, dry_run: bool) -> tuple[bool, str]:
    if dry_run:
        return True, f'[dry-run] 将创建 Junction: {link} → {target}'
    try:
        parent = os.path.dirname(link)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if sys.platform != "win32":
            os.symlink(target, link, target_is_directory=True)
            if os.path.islink(link):
                return True, f'✅ 软链接已创建: {link} → {target}'
            return False, f'❌ 软链接创建失败: {link}'
        safe_link = link.replace("'", "''")
        safe_target = target.replace("'", "''")
        cmd = [
            'powershell', '-NoProfile', '-Command',
            f"New-Item -ItemType Junction -Path '{safe_link}' -Target '{safe_target}' -Force | Out-Null",
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if is_junction(link):
            return True, f'✅ Junction 已创建: {link} → {target}'
        return False, f'❌ Junction 创建失败: {result.stderr.strip()[:200]}'
    except Exception as e:
        return False, f'❌ Junction 创建异常: {e}'


def ensure_junction_group(root: str, subdir: str, truth: str, entries: list, dry_run: bool,
                          assume_yes: bool = False) -> list[str]:
    reports = []
    if not os.path.isdir(truth):
        # 2026-12-09：真身目录不存在时**跳过** Junction 治理而非报错。
        # 精简仓库（刻意不维护 skills/rules/agents 实体目录）原本会被这条 ❌ 反复判失败，
        # 而此时并没有任何入口需要被挂载。0 技能是合法状态。
        reports.append(f'⏭️ 真身目录不存在，跳过 {subdir} 入口挂载: {truth}')
        return reports

    for entry in entries:
        link = os.path.join(root, entry, subdir)
        if os.path.lexists(link):
            if is_junction(link):
                try:
                    target = os.readlink(link)
                except Exception:
                    target = '?'
                if normalize_link_path(target) == normalize_link_path(truth):
                    reports.append(f'✅ {entry}/{subdir} → Junction 指向正确')
                else:
                    if dry_run:
                        # 2026-11-13 修：旧实现在这里先 rmdir 再调 create_junction，
                        # dry-run 下后者只返回报告不重建，结果入口被真删掉。
                        reports.append(f'[dry-run] 将重建 {entry}/{subdir}: {target} → {truth}')
                        continue
                    reports.append(f'⚠️ {entry}/{subdir} 指向 {target}，应为 {truth}，重建...')
                    try:
                        if sys.platform != "win32":
                            os.unlink(link)
                        else:
                            os.rmdir(link)
                        ok, msg = create_junction(link, truth, dry_run)
                        reports.append(msg)
                    except Exception as e:
                        reports.append(f'❌ 重建失败: {e}')
            else:
                # 2026-10-31 修：真实目录替换将递归删除其中全部内容（rmtree），
                # 此前无任何确认闸门。现要求显式 --yes 才执行；否则跳过并给出指引。
                if not dry_run and not assume_yes:
                    reports.append(
                        f'⛔ {entry}/{subdir} 是真实目录（非 Junction）。将其替换为 Junction 会'
                        f'递归删除该目录，为防误删已跳过；确认其中没有独有文件后，加 --yes 重跑。')
                    continue
                reports.append(f'⚠️ {entry}/{subdir} 是真实目录（非 Junction），将其安全替换为 Junction...')
                if not dry_run:
                    try:
                        import shutil
                        shutil.rmtree(link)
                        ok, msg = create_junction(link, truth, dry_run)
                        reports.append(msg)
                    except Exception as e:
                        reports.append(f'❌ 转换失败: {e}')
        else:
            ok, msg = create_junction(link, truth, dry_run)
            reports.append(msg)
    return reports


def ensure_hardlink(source_file: str, target_link: str, dry_run: bool) -> str:
    """确保 target_link 是 source_file 的 NTFS 硬链接

    2026-11-13 修：旧实现先 os.remove(target_link) 再 cmd /c mklink /H（还带
    shell=True），一旦建链接失败，目标文件就没了。现改为先在临时名上 os.link，
    成功后再 os.replace 原子替换到目标名；失败则只清掉临时文件，原目标保持不动。
    """
    if not os.path.isfile(source_file):
        return f'❌ 源文件不存在: {source_file}'
    
    info_src = get_win32_file_info(source_file)
    info_tgt = get_win32_file_info(target_link)
    
    if info_src and info_tgt and info_src['index'] == info_tgt['index']:
        return f'✅ 硬链接已对齐: {os.path.basename(target_link)} ↔ {os.path.basename(source_file)} (inode: {info_src["index"]})'

    # git clone / zip 解压不保留硬链接：只要两份文件内容一致即视为已对齐。
    try:
        if os.path.isfile(target_link):
            with open(source_file, 'rb') as _fa, open(target_link, 'rb') as _fb:
                if _fa.read() == _fb.read():
                    return f'✅ 内容一致（独立文件，clone/解压不保留硬链接）: {os.path.basename(target_link)}'
    except OSError:
        pass
    
    if dry_run:
        return f'[dry-run] 将建立硬链接: {target_link} → {source_file}'
    
    tmp_link = target_link + '.hardlink_tmp'
    try:
        parent = os.path.dirname(target_link)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if os.path.lexists(tmp_link):
            os.remove(tmp_link)
        os.link(source_file, tmp_link)
        os.replace(tmp_link, target_link)
        return f'✅ 硬链接创建成功: {os.path.basename(target_link)} ↔ {os.path.basename(source_file)}'
    except Exception as e:
        # 失败路径：只清理临时文件，target_link 保持原样
        try:
            if os.path.lexists(tmp_link):
                os.remove(tmp_link)
        except Exception:      # silent-ok: 清理临时文件失败不影响主流程，最终仍返回 ❌
            pass
        return f'❌ 硬链接创建失败 {target_link}: {e}'


def sync_codex_agents(root: str, dry_run: bool) -> list[str]:
    """将 .agents/agents/*.md 自动转写为符合 Codex 官方规范的 .codex/agents/*.toml"""
    reports = []
    truth_agents = os.path.join(root, '.agents', 'agents')
    codex_agents = os.path.join(root, '.codex', 'agents')
    
    if not os.path.isdir(truth_agents):
        return ['⏭️ 真身 .agents/agents/ 不存在，跳过 Codex 转写']
    
    if not os.path.exists(codex_agents):
        if not dry_run:
            os.makedirs(codex_agents, exist_ok=True)
            
    # 解析真身 md
    expected_tomls = set()
    for f in sorted(os.listdir(truth_agents)):
        if not f.endswith('.md'):
            continue
        md_path = os.path.join(truth_agents, f)
        with open(md_path, 'r', encoding='utf-8') as fp:
            content = fp.read()
            
        name = os.path.splitext(f)[0]
        desc = ''
        instructions = content
        fm_match = re.match(r'^---\s*\n(.*?)\n---\s*\n(.*)$', content, re.DOTALL)
        if fm_match:
            fm_text = fm_match.group(1)
            instructions = fm_match.group(2).strip()
            for line in fm_text.split('\n'):
                line = line.strip()
                if line.startswith('name:'):
                    name = line[len('name:'):].strip().strip('"').strip("'")
                elif line.startswith('description:'):
                    desc = line[len('description:'):].strip().strip('"').strip("'")
                    
        toml_filename = f'{name}.toml'
        expected_tomls.add(toml_filename)
        toml_path = os.path.join(codex_agents, toml_filename)
        
        # 2026-10-31 修：旧实现手工拼 TOML——description 含双引号会产出非法 TOML，
        # 多行串只转义 """，对行尾反斜杠等边界同样踩坑。JSON 字符串转义是 TOML
        # basic-string 转义的兼容子集（\" \\ \n \uXXXX），统一用 json.dumps 生成，
        # 值语义与原多行串完全一致。
        toml_content = (
            f'name = {json.dumps(name, ensure_ascii=False)}\n'
            f'description = {json.dumps(desc, ensure_ascii=False)}\n'
            f'developer_instructions = {json.dumps(instructions, ensure_ascii=False)}\n'
        )
        
        needs_write = True
        if os.path.isfile(toml_path):
            with open(toml_path, 'r', encoding='utf-8') as tf:
                if tf.read() == toml_content:
                    needs_write = False
                    reports.append(f'✅ .codex/agents/{toml_filename} (已是最新)')
        
        if needs_write:
            if dry_run:
                reports.append(f'[dry-run] 将生成 .codex/agents/{toml_filename}')
            else:
                with open(toml_path, 'w', encoding='utf-8') as tf:
                    tf.write(toml_content)
                reports.append(f'🔧 .codex/agents/{toml_filename} (已按真身生成/更新)')
                
    # 清理已在真身删除的 toml
    if os.path.isdir(codex_agents):
        for f in os.listdir(codex_agents):
            if f.endswith('.toml') and f not in expected_tomls:
                tp = os.path.join(codex_agents, f)
                if dry_run:
                    reports.append(f'[dry-run] 将清理孤立 toml: .codex/agents/{f}')
                else:
                    os.remove(tp)
                    reports.append(f'🗑️ 清理孤立 toml: .codex/agents/{f}')
                    
    return reports


def update_docs(root: str, entity_names: set, dry_run: bool) -> list[str]:
    reports = []
    names_str = '、'.join(f'`{n}`' for n in sorted(entity_names))
    new_line = DOC_LIST_PREFIX + names_str

    for rel in DOCS:
        p = os.path.join(root, rel)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, 'r', encoding='utf-8') as f:
                content = f.read()
        except Exception as e:
            reports.append(f'⚠️ {rel}: 读取失败 {e}')
            continue

        pattern = r'- 当前可用 Skill[^\n]*'
        m = re.search(pattern, content)
        if not m:
            # 2026-12-09：文档刻意不硬编码 skill 列表是合法做法（清单以
            # .agents/skills.json 为单一事实源），用中性提示而非 ⚠️ 漂移标记，
            # 与 index_consistency.py 的口径保持一致。
            reports.append(f'⏭️ {rel}: 未找到"当前可用 Skill"行，跳过（清单以 .agents/skills.json 为准）')
            continue
        if m.group(0) == new_line:
            reports.append(f'✅ {rel}: 列表已是最新（{len(entity_names)} 项）')
            continue
        if dry_run:
            reports.append(f'ℹ️ [dry-run] {rel}: 列表将更新为 {len(entity_names)} 项')
            continue
        content = content.replace(m.group(0), new_line)
        try:
            with open(p, 'w', encoding='utf-8') as f:
                f.write(content)
            reports.append(f'✅ {rel}: 列表已同步（{len(entity_names)} 项）')
        except Exception as e:
            reports.append(f'⚠️ {rel}: 写入失败 {e}')

    return reports


def sync_project(root: str, dry_run: bool, visited: set, assume_yes: bool = False) -> int:
    key = os.path.normpath(root)
    if key in visited:
        print(f'⚠️ 跳过已同步项目: {root}（防死循环）')
        return 0
    visited.add(key)

    truth_skills = get_truth_dir(root)
    truth_rules = os.path.join(root, '.agents', 'rules')
    truth_agents = os.path.join(root, '.agents', 'agents')

    print(f'📂 项目: {root}')
    print(f'📦 真身技能目录: {truth_skills}')

    # ========== 1. Junction 挂载治理（全部指向真身，单点维护）==========
    print()
    print('🔗 === 软连接(Junction) 单点治理 ===')
    print('--- skills 入口 ---')
    for r in ensure_junction_group(root, 'skills', truth_skills, SKILLS_JUNCTION_ENTRIES, dry_run, assume_yes):
        print(f'  {r}')
        
    print('--- rules 入口 ---')
    for r in ensure_junction_group(root, 'rules', truth_rules, RULES_JUNCTION_ENTRIES, dry_run, assume_yes):
        print(f'  {r}')
        
    print('--- agents 入口 (Markdown) ---')
    for r in ensure_junction_group(root, 'agents', truth_agents, AGENTS_JUNCTION_ENTRIES, dry_run, assume_yes):
        print(f'  {r}')

    # ========== 2. Codex 官方 TOML 规范自动转写 ==========
    print()
    print('⚙️ === Codex TOML 官方规范自动转写 ===')
    for r in sync_codex_agents(root, dry_run):
        print(f'  {r}')

    # ========== 3. 扫描 Skill 实体 ==========
    entities = {}
    if os.path.isdir(truth_skills):
        for name in sorted(os.listdir(truth_skills)):
            d = os.path.join(truth_skills, name)
            if os.path.isdir(d) and not name.startswith('.') and os.path.isfile(os.path.join(d, 'SKILL.md')):
                entities[name] = {
                    'desc': extract_description(d),
                    'has_script': has_scripts(d),
                }
    print()
    print(f'📦 扫描到 {len(entities)} 个 skill 实体')

    # ========== 4. 更新 skills.json 索引 ==========
    truth_json = os.path.join(root, '.agents', 'skills.json')

    # 2026-12-09：两份索引都不存在时视为「空索引」而非崩溃，
    # 让 0 技能的精简仓库也能跑通同步（最终写出 {"skills": {}}）。
    if os.path.isfile(truth_json):
        with open(truth_json, 'r', encoding='utf-8') as f:
            data = json.load(f)
    else:
        data = {'skills': {}}
    if not isinstance(data.get('skills'), dict):
        data['skills'] = {}

    changes = {'add': [], 'remove': [], 'fix_path': []}

    for name, meta in entities.items():
        entry = {
            'path': f'.agents/skills/{name}/',
            'description': meta['desc'] or name,
            'triggers': [name],
            'has_script': meta['has_script'],
        }
        if name not in data['skills']:
            data['skills'][name] = entry
            changes['add'].append(name)
        else:
            old = data['skills'][name]
            if old.get('path') != entry['path']:
                old['path'] = entry['path']
                changes['fix_path'].append(name)
            if entry['description'] and old.get('description') != entry['description']:
                old['description'] = entry['description']

    for name in list(data['skills'].keys()):
        if name not in entities:
            del data['skills'][name]
            changes['remove'].append(name)

    # 写入权威索引 .agents/skills.json
    if not dry_run:
        truth_json_path = os.path.join(root, '.agents', 'skills.json')
        with open(truth_json_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write('\n')

    # ========== 5. Hardlink 治理（根文档与索引同一 inode）==========
    print()
    print('🖇️ === Hardlink 硬链接治理 ===')
    agents_md = os.path.join(root, 'AGENTS.md')
    claude_md = os.path.join(root, 'CLAUDE.md')
    print('  ' + ensure_hardlink(agents_md, claude_md, dry_run))

    # skills.json 客户端副本（仅当对应客户端目录已存在时才维护，避免凭空制造漂移）
    truth_json_path = os.path.join(root, '.agents', 'skills.json')
    for d in ('.claude', '.codex'):
        client_dir = os.path.join(root, d)
        if not os.path.isdir(client_dir):
            continue
        target_link = os.path.join(client_dir, 'skills.json')
        if not os.path.exists(target_link):
            continue
        print('  ' + ensure_hardlink(truth_json_path, target_link, dry_run))

    # ========== 6. 更新文档 Skill 列表（AGENTS.md/CLAUDE.md）==========
    print()
    print('📄 === 文档 Skill 列表同步 ===')
    for r in update_docs(root, set(entities.keys()), dry_run):
        print(f'  {r}')

    # ========== 7. 报告 ==========
    print()
    print(f'📝 新增 Skill: {changes["add"] or "无"}')
    print(f'🗑️  删除 Skill: {changes["remove"] or "无"}')
    # 2026-12-09：无 path 修正时不打 🔧（该 emoji 是 --check 的漂移标记，
    # 恒定打印会让 --check 永远误判）。
    if changes['fix_path']:
        print(f'🔧 修正 path: {changes["fix_path"]}')
    else:
        print('📄 修正 path: 无')
    print(f'📄 最终索引数: {len(data["skills"])}')
    if not dry_run:
        print('✅ 全端治理与同步完成')
    else:
        print('ℹ️  dry-run 模式，未写入文件')

    # ========== 8. 关联项目自动同步 ==========
    dep_roots = TRUTH_DEPENDENTS.get(os.path.normpath(truth_skills), [])
    for dep_root in dep_roots:
        if os.path.normpath(dep_root) in visited:
            continue
        print()
        print(f'🔄 === 关联项目自动同步: {dep_root} ===')
        sync_project(dep_root, dry_run, visited, assume_yes)

    return 0


def main() -> int:
    dry_run = '--dry-run' in sys.argv
    assume_yes = '--yes' in sys.argv
    check = '--check' in sys.argv

    if not check:
        return sync_project(PROJECT_ROOT, dry_run, set(), assume_yes)

    # --check：强制 dry-run，并按输出里的漂移标记判定退出码（不写任何文件）
    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    with redirect_stdout(buf):
        code = sync_project(PROJECT_ROOT, True, set(), assume_yes)
    output = buf.getvalue()
    sys.stdout.write(output)

    drift_markers = ('❌', '⚠️', '🔧', '[dry-run]', 'ℹ️ [dry-run]')
    hits = [m for m in drift_markers if m in output]
    if code != 0 or hits:
        print()
        print(f'❌ [sync_skills --check] 检测到漂移（命中标记: {", ".join(hits) or "非零退出码"}），请运行不带 --check 的同步修复')
        return 1
    print()
    print('✅ [sync_skills --check] 全端入口、索引与文档列表均已对齐，无漂移')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
