"""The work behind map.py: measure, judge, write the page, print the report."""
import argparse, collections, datetime, glob, json, os, re, shutil, subprocess, sys, tempfile, time, webbrowser
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

DAYS = 30         # how far back the saved sessions are counted (Claude Code deletes older ones by default)
OLD = 60          # a skill that was last used longer ago than this counts as not used
NEW = 14          # a skill younger than this gets time before anybody calls it unused
SMALL = 20        # below this a skill is only a name: Claude Code dropped its description to save room
LONG_SKILL = 200  # tokens; a description needs about half of that
LONG_FILE = 2000  # tokens in one memory file
LONG_LINES = 200  # the size Claude Code's own docs advise for one memory file
SCAN_SECONDS = 25
PART = 24000      # characters per --read part; Claude Code cuts command output at 30,000

HOME = Path.home()
CONFIG = Path(os.environ.get('CLAUDE_CONFIG_DIR') or HOME / '.claude')
SETTINGS, PARKED, BACKUPS = CONFIG / 'settings.json', CONFIG / 'map-off', CONFIG / 'map-backups'
LAST = Path(tempfile.gettempdir()) / 'claude-map-last.json'       # what the numbers of the last report stand for
UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f-]{27}$')
SOURCE = {'usersettings': 'user', 'user': 'user', 'projectsettings': 'project', 'localsettings': 'project', 'project': 'project',
          'plugin': 'plugin', 'built-in': 'own', 'builtin': 'own', 'bundled': 'own', 'syncedskills': 'claude.ai', 'claude.ai sync': 'claude.ai'}


# ---------- asking Claude Code ----------

def find_claude():
    """The Claude Code that runs this session, else the first one found. The desktop app is not on the PATH."""
    running = os.environ.get('CLAUDE_CODE_EXECPATH') or ''
    if os.path.basename(running).lower().startswith('claude') and os.path.isfile(running):
        return running
    found = shutil.which('claude')
    if found:
        return found
    roaming = os.environ.get('APPDATA') or str(HOME / 'AppData' / 'Roaming')
    for p in (HOME / '.local/bin/claude', HOME / '.local/bin/claude.exe', HOME / '.claude/local/claude',
              '/opt/homebrew/bin/claude', '/usr/local/bin/claude', os.path.join(roaming, 'npm', 'claude.cmd')):
        if os.path.isfile(str(p)):
            return str(p)
    app = glob.glob(str(HOME / 'Library/Application Support/Claude/claude-code/**/claude.app/Contents/MacOS/claude'), recursive=True)
    app += glob.glob(os.path.join(roaming, 'Claude', 'claude-code', '**', 'claude.exe'), recursive=True)
    if app:
        return max(app, key=os.path.getmtime)
    sys.exit('NO CLAUDE: the "claude" program was not found. Open Claude Code in a terminal and type /map there.')


def ask(command, settings=None, limit=60):
    """Run one of Claude Code's own commands. These call no model, so they cost nothing.
    `settings` count for this one run only; they go through a file because Windows breaks quotes."""
    cmd = [find_claude(), '-p', command, '--no-session-persistence', '--output-format', 'stream-json', '--verbose']
    path, events = None, []
    try:
        if settings:
            fd, path = tempfile.mkstemp('.json', 'claude-map-')
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(settings, f)
            cmd += ['--settings', path]
        with tempfile.TemporaryFile() as out:       # a file, not a pipe: a program left behind cannot block a file
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL)
            try:
                p.wait(limit)
            except subprocess.TimeoutExpired:
                p.kill()
            out.seek(0)
            for line in out.read().decode('utf-8', 'replace').splitlines():
                try:
                    events.append(json.loads(line))
                except ValueError:
                    pass
    except OSError as e:
        sys.exit('NO CLAUDE: could not start Claude Code (%s).' % e)
    finally:
        if path:
            os.unlink(path)
    return [e for e in events if isinstance(e, dict)]


def number(text):
    m = re.search(r'([\d.,]+)\s*([km]?)', text.strip().lower())
    if not m or '<' in text:
        return 5
    return int(float(m[1].replace(',', '') or 0) * {'k': 1000, 'm': 1000000}.get(m[2], 1))


def read_tables(text):
    """The same numbers from the text of /context, for a Claude Code that does not give them as data."""
    head = re.search(r'\*\*Tokens:\*\*\s*([\d.,]+\s*[km]?)\s*/\s*([\d.,]+\s*[km]?)', text, re.I)
    if not head:
        return None
    use = {'total_tokens': number(head[1]), 'raw_max_tokens': number(head[2]), 'categories': [], 'skills': [], 'mcp_tools': [], 'memory_files': [], 'agents': []}
    names = {'skill': ('skills', 'name'), 'tool': ('mcp_tools', 'name'), 'path': ('memory_files', 'path'), 'agent type': ('agents', 'agent_type'), 'category': ('categories', 'name')}
    columns = None
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip('|').split('|')] if line.strip().startswith('|') else None
        if not cells:
            columns = None
        elif columns is None:
            columns = [c.lower() for c in cells]
        elif not set(line) <= set('|-: ') and len(cells) == len(columns):
            row = dict(zip(columns, cells))
            kind = next((k for k in names if k in row), None)
            if kind:
                use[names[kind][0]].append({names[kind][1]: row[kind], 'tokens': number(row.get('tokens', '0')),
                                            'source': row.get('source', ''), 'server_name': row.get('server', ''), 'type': row.get('type', '')})
    return use


def context(settings=None, limit=60):
    """(numbers behind /context, what Claude Code said when it started)"""
    events = ask('/context all', settings, limit)
    use = next((e['context_usage'] for e in events if e.get('context_usage')), None)
    if not use:
        use = read_tables(next((str(e.get('result') or '') for e in events if e.get('type') == 'result'), ''))
    return use, next((e for e in events if e.get('subtype') == 'init'), {})


def skill_doctor():
    """{name: (uses, last used, shown to Claude, source)}; empty on a Claude Code without /skill-doctor."""
    text = next((str(e.get('result') or '') for e in ask('/skill-doctor', {'disableAllHooks': True}) if e.get('type') == 'result'), '')
    row = re.compile(r'(?m)^\s+(\S.*?)\s{2,}(\S.*?)\s{2,}(< ?\d+|\S+)\s+(\S+)\s+([\d,.]+[km]?)\u00d7\s+(.+?)\s*$')
    return {m[1]: (number(m[5]), '' if m[6] == 'never' else m[6], m[3] != '-', m[2]) for m in row.finditer(text)}


def skill_counts():
    """The same counts from Claude Code's own state file, for when /skill-doctor gives nothing."""
    path = CONFIG / '.claude.json' if os.environ.get('CLAUDE_CONFIG_DIR') else HOME / '.claude.json'
    out = {}
    try:
        for name, u in json.loads(read(path) or '{}').get('skillUsage', {}).items():
            day = datetime.date.fromtimestamp(u['lastUsedAt'] / 1000).isoformat() if u.get('lastUsedAt') else ''
            out[name] = {'n': u.get('usageCount', 0), 'last': day}
    except (ValueError, AttributeError, TypeError, KeyError, OSError):
        pass
    return out


# ---------- counting uses in the saved sessions ----------

MARK, TYPED = b'"type":"tool_use","id":"', b'"content":"<command-'
CALL = re.compile(rb'([^"]+)","name":"(?:(mcp__[^"]+)|(Skill)|(?:Agent|Task))"(?:,"input":\{"skill":"([^"]+)")?')
KIND = re.compile(rb'"subagent_type":"([^"]+)"')
SLASH = re.compile(rb'<command-name>/([^<]{1,80})</command-name>')
STAMP = re.compile(rb'"timestamp":"(\d{4}-\d\d-\d\d)')


def scan(job):
    """Tool calls in one saved session: [(call id, kind, name, day)]. None when the time is up."""
    path, day, stop = job
    if time.time() > stop:
        return None
    found, tail, n = [], b'', 0
    try:
        with open(path, 'rb', buffering=0) as f:
            while True:
                data = f.read(1 << 22)
                if not data:
                    break
                data = tail + data
                i = data.find(MARK)
                while i >= 0:
                    m = CALL.match(data, i + len(MARK))
                    if m:
                        t = STAMP.search(data, m.end(), m.end() + 200000)
                        when = t[1].decode() if t else day
                        if m[2]:
                            found.append((m[1], 'mcp', m[2].decode('utf-8', 'replace'), when))
                        elif m[3]:
                            if m[4]:
                                found.append((m[1], 'skill', m[4].decode('utf-8', 'replace'), when))
                        else:
                            end = data.find(MARK, m.end())
                            k = KIND.search(data, m.end(), min(end if end > 0 else len(data), m.end() + 60000))
                            found.append((m[1], 'agent', k[1].decode('utf-8', 'replace') if k else 'general-purpose', when))
                    i = data.find(MARK, i + 20)
                i = data.find(TYPED)
                while i >= 0:
                    m = SLASH.search(data, i, i + 400)
                    if m:
                        found.append((b'%s %d' % (m[1], n), 'skill', m[1].decode('utf-8', 'replace'), day))
                        n += 1
                    i = data.find(TYPED, i + 20)
                tail = data[-600:]
    except OSError:
        pass
    return found


def saved_uses():
    """({kind: {name: {'n', 'last'}}}, what was covered). A call copied into two files counts once."""
    now, files = time.time(), []
    for root, _, names in os.walk(str(CONFIG / 'projects')):
        for name in names:
            if name.endswith('.jsonl'):
                p = os.path.join(root, name)
                try:
                    s = os.stat(p)
                except OSError:
                    continue
                if s.st_size and now - s.st_mtime < DAYS * 86400:
                    files.append((s.st_mtime, p))
    files.sort(reverse=True)            # newest first, so that a time limit drops the oldest
    jobs = [(p, datetime.date.fromtimestamp(t).isoformat(), now + SCAN_SECONDS) for t, p in files]
    try:
        with ProcessPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
            results = list(pool.map(scan, jobs, chunksize=2))
    except Exception:                   # some locked-down computers allow no extra processes
        results = [scan(j) for j in jobs]
    since = datetime.date.fromtimestamp(now - DAYS * 86400).isoformat()
    calls, uses = {}, {k: collections.defaultdict(lambda: {'n': 0, 'last': ''}) for k in ('mcp', 'skill', 'agent')}
    for (path, _, _), found in zip(jobs, results):
        for key, kind, name, day in found or ():
            key = (key, path) if kind == 'skill' and b' ' in key else key
            if key not in calls or day < calls[key][2]:
                calls[key] = kind, name, day
    for kind, name, day in calls.values():
        if day < since:
            continue
        u = uses[kind][name]            # an MCP call keeps its full name, mcp__SERVER__TOOL
        u['n'] += 1
        u['last'] = max(u['last'], day)
    read = [f for f, r in zip(files, results) if r is not None]
    first = datetime.date.fromtimestamp(read[-1][0]) if read else datetime.date.today()
    return uses, {'files': len(files), 'read': len(read), 'since': since if len(read) == len(files) else first.isoformat(),
                  'span': (datetime.date.today() - first).days}


def ago(day):
    if not day:
        return ''
    n = (datetime.date.today() - datetime.date.fromisoformat(day)).days
    return 'today' if n <= 0 else '1 day ago' if n == 1 else '%d days ago' % n


# ---------- files on disk ----------

def read(path):
    try:
        with open(str(path), encoding='utf-8-sig', errors='replace') as f:
            return f.read()
    except OSError:
        return ''


def field(text, name):
    """One field from the block between --- and --- at the top of a skill or agent file."""
    top = re.match(r'---\s*\n(.*?)\n---', text, re.S)
    m = top and re.search(r'(?ms)^%s:[ \t]*(.*?)(?=^[\w-]+:|\Z)' % name, top[1] + '\n')
    return re.sub(r'\s+', ' ', re.sub(r'^[>|][+-]?', '', m[1].strip())).strip(' "\'') if m else ''


def parents():
    here = Path.cwd()
    return [here] + list(here.parents)


def index_files(plugins):
    """Where each skill and agent of the user lives: {('skill', source, name): (path, description)}"""
    out = {}
    roots = [('user', CONFIG)] + [('project', p / '.claude') for p in parents() if p / '.claude' != CONFIG]
    roots += [('plugin', Path(p['path'])) for p in plugins]
    prefix = {str(Path(p['path'])): p['name'] + ':' for p in plugins}
    for source, root in roots:
        for kind, pattern in (('skill', 'skills/*/SKILL.md'), ('skill', 'commands/**/*.md'), ('agent', 'agents/**/*.md')):
            try:
                paths = sorted(root.glob(pattern))
            except OSError:
                continue
            for p in paths:
                text = read(p)
                names = {p.parent.name if p.name == 'SKILL.md' else p.stem, field(text, 'name')} - {''}
                for n in names:
                    out.setdefault((kind, source, prefix.get(str(root), '') + n), (p, field(text, 'description')))
    return out


def age(path):
    """Days since this file came to this computer."""
    try:
        return (time.time() - os.stat(str(path)).st_ctime) / 86400
    except OSError:
        return 999


# ---------- reading the memory files ----------

OLD_MODEL = re.compile(r'\b(claude[- ]?(?:instant|[123](?:[.-]\d)?\b)|(?:opus|sonnet|haiku)[- ]?[34](?:[.-]\d+)?\b|claude-(?:3|opus-4|sonnet-4|haiku-4|haiku-3)[\w.-]*|gpt-[34][\w.-]*)', re.I)
BY_ITSELF = re.compile(r'think (?:step[- ]by[- ]step|hard|carefully|deeply)|step by step|deep breath|you are an? (?:expert|senior|world|helpful|highly|professional|experienced)|'
                       r'ultrathink|do not hallucinate|don.t hallucinate|do(?:n.t| not) be lazy|be (?:thorough|concise and clear|helpful)|write (?:clean|good|high[- ]quality) code|'
                       r'best practices|(?:always )?read (?:the )?files? before edit', re.I)
SECRET = re.compile(r'sk-[A-Za-z0-9_-]{16,}|gh[pousr]_\w{20,}|xox[abprs]-[\w-]{10,}|AKIA[0-9A-Z]{12,}|AIza[\w-]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY|(?<=password: )\S{6,}|(?<=password=)\S{6,}', re.I)
ELSEWHERE = re.compile(r'\b(vps|ssh|server|remote|windows|linux|desktop|docker|container|save|write|create|make|generate|put|copy|store|export|new)\b', re.I)


def exists(p):
    try:
        return os.path.exists(os.path.expanduser(p))
    except (OSError, ValueError):
        return True


def dead_paths(line, base):
    """[(path, sure)] for the files a line points at that are not there. Only what is clear counts as sure."""
    out = []
    bare = re.sub(r'`[^`]*`', ' ', line)
    for m in re.finditer(r'(?:^|(?<=\s))@((?:\\ |[^\s`])+)', bare):
        p = m[1].replace('\\ ', ' ').rstrip('.,;:)')
        if re.search(r'\.\w{1,5}$', p) and '@' not in p and not exists(p if re.match(r'[~/]|\w:', p) else os.path.join(str(base), p)):
            out.append(('@' + p, True))
    for m in re.finditer(r'`([^`]+)`', line):
        p = m[1].strip()
        if re.search(r'[<>*{}$|\u2026]|\.\.\.|://|^@', p) or not re.search(r'[/\\]', p):
            continue
        short = re.sub(r':\d+$', '', re.split(r'\s+-|\s', p)[0]).rstrip('.,;:)')
        if exists(p) or exists(short) or any(re.match(r'[A-Z_]{3,}$', part) for part in re.split(r'[/\\]', short)):
            continue                    # there, or a stand-in such as ~/Movies/NAME
        sure = not ELSEWHERE.search(line)
        if re.match(r'~[/\\]', p):
            out.append((short, sure))
        elif re.match(r'/|[A-Za-z]:[\\/]', p):
            parts = Path(short).parts
            if len(parts) > 3 and exists(str(Path(*parts[:3]))):        # else the path belongs to another computer
                out.append((short, sure))
        elif re.search(r'\.\w{1,5}$', short):
            places = [str(base)] + [str(q) for q in parents()[:4]]
            top = re.split(r'[/\\]', short)[0]
            if not any(exists(os.path.join(q, short)) for q in places) and top not in ('.', '..'):
                if any(exists(os.path.join(q, top)) for q in places):
                    out.append((short, sure))
                elif CONFIG not in [Path(base)] + list(Path(base).parents):     # the folder is gone too; in your own file it can mean another project
                    out.append((short, False))
    return out


def not_loaded(loaded):
    """Memory files that are here but that Claude Code did not load, for example because a setting leaves them out."""
    have, out = {os.path.realpath(p) for p in loaded}, []
    for p in parents():
        for name in ('CLAUDE.md', '.claude/CLAUDE.md', 'CLAUDE.local.md'):
            f = p / name
            if p / '.claude' != CONFIG and p != HOME and os.path.realpath(str(f)) not in have and read(f).strip():
                out.append(str(f))
    return out


def plain(line):
    return re.sub(r'[^\w]+', ' ', line.lower()).strip()


def check_file(path, seen):
    """What a script can see in one instruction file: [(line, kind, sure, text)]. Judging the words is Claude's part."""
    out, fence, top = [], False, False
    for n, line in enumerate(read(path).splitlines(), 1):
        if n == 1 and line.strip() == '---' or top:
            top = n == 1 or line.strip() != '---'
            continue
        if line.strip().startswith('```'):
            fence = not fence
        if SECRET.search(line):
            out.append((n, 'secret', True, 'looks like a password or key; it loads into every session'))
        if fence:
            continue
        for p, sure in dead_paths(line, Path(path).parent):
            out.append((n, 'dead', sure, 'points at %s, which is not on this computer' % p))
        m = OLD_MODEL.search(line)
        if m:
            out.append((n, 'old', False, 'names an older model (%s)' % m[0]))
        if BY_ITSELF.search(line):
            out.append((n, 'habit', False, 'may tell Claude what it does by itself'))
        words = plain(line)
        if seen is not None and len(words) >= 25 and not re.match(r'\s*[#|]', line):
            bag = frozenset(words.split())
            twin = seen['same'].get(words)
            if not twin and len(bag) >= 6 and len(seen['bags']) < 1500:
                twin = next((w for b, w in seen['bags'] if len(b & bag) >= 0.85 * len(b | bag)), None)
            if twin:
                out.append((n, 'double', True, 'says the same as line %d%s' % (twin[1], '' if twin[0] == path else ' of ' + tilde(twin[0]))))
            else:
                seen['same'][words] = path, n
                seen['bags'].append((bag, (path, n)))
    return out


def tilde(p):
    p = str(p)
    return '~' + p[len(str(HOME)):] if p.startswith(str(HOME)) else p


# ---------- the audit ----------

def short(n):
    return '?' if n is None else '%gM' % (n / 1e6) if n >= 1e6 else '%.1fk' % (n / 1000) if n >= 1000 else str(int(n))


def many(n, word):
    return '%d %s%s' % (n, word, '' if n == 1 else 's')


def gain(before, after):
    """Tokens saved between two measurements. Some older versions book freed skill tokens under
    "System tools", so the total stays the same; a growth there is taken off again."""
    tools = [next((c['tokens'] for c in u.get('categories', []) if c['name'] == 'System tools'), 0) for u in (before, after)]
    return before['total_tokens'] - after['total_tokens'] + max(0, tools[1] - tools[0])


def server_costs(names, usable, base0):
    """What each server costs: every one is measured alone, minus what they share. Falls back to a share of the total."""
    if not names:
        return {}, {}
    quiet = {'disableAllHooks': True}
    off = lambda keep: dict(quiet, deniedMcpServers=[{'serverName': n} for n in names if n != keep])
    start = time.time()
    with ThreadPoolExecutor(4) as pool:         # four at once: each run starts a whole Claude Code
        empty = pool.submit(context, off(None))
        alone = {n: pool.submit(lambda n=n: context(off(n), 30)[0] if time.time() - start < 40 else None) for n in usable}
        none = empty.result()[0]
        alone = {n: f.result() for n, f in alone.items()}
    if not none:
        return {n: None for n in names}, {}
    everything = max(0, base0['total_tokens'] - none['total_tokens'])
    got = {n: u['total_tokens'] - none['total_tokens'] for n, u in alone.items() if u}
    if len(got) == len(usable) and len(got) > 1:
        shared = max(0, (sum(got.values()) - everything) / (len(got) - 1))
        got = {n: max(0, round(v - shared)) for n, v in got.items()}
    costs, guessed = {n: 0 for n in names}, {}
    missing = [n for n in usable if n not in got]
    left = max(0, everything - sum(got.values()))
    for n in missing:
        guessed[n] = True
        got[n] = round(left / len(missing))
    costs.update(got)
    return costs, guessed


def collect():
    with ThreadPoolExecutor(4) as pool:
        jobs = [pool.submit(context), pool.submit(context, {'disableAllHooks': True}), pool.submit(skill_doctor), pool.submit(saved_uses)]
        (use, init), (base0, _) = jobs[0].result(), jobs[1].result()
        if not use:
            for j in jobs:
                j.cancel()
            sys.exit('NO NUMBERS: this Claude Code gave no /context numbers. Run "claude update" in a terminal, then type /map again.')
        base0 = base0 or use
        servers = [s for s in init.get('mcp_servers', []) if s.get('status') != 'disabled']
        costs, guessed = server_costs([s['name'] for s in servers], [s['name'] for s in servers if s.get('status') == 'connected'], base0)
        doctor, (saved, cover) = jobs[2].result(), jobs[3].result()
    if not doctor:
        for name, u in skill_counts().items():
            if u['n'] > saved['skill'][name]['n']:
                saved['skill'][name] = u

    early = cover['read'] < 5 or cover['span'] < 7
    window = ' yet' if early else ' in the last %d days' % cover['span']
    plugins = [p for p in init.get('plugins', []) if not str(p.get('source', '')).endswith('@builtin') and p.get('path') and os.path.isdir(p['path'])]
    files, items = index_files(plugins), []

    def add(kind, name, tokens, **more):
        i = dict({'kind': kind, 'name': name, 'tokens': tokens, 'uses': None, 'last': '', 'verdict': 'KEEP', 'why': '', 'how': '', 'save': 0, 'id': '', 'plugin': '', 'src': ''}, **more)
        items.append(i)
        return i

    def judge(i, found, unused_for=''):
        """KEEP or CUT by use. No verdict before there is enough to see."""
        if i['uses']:
            days = re.match(r'(\d+) days', i['last'])
            if days and int(days[1]) > OLD:
                i.update(verdict='CUT', why='Last used %s.' % i['last'], old=True)
            else:
                i['why'] = 'You use it.'
        elif i['uses'] is None:
            i['why'] = 'No count for this one, so no advice.'
        elif found and age(found[0]) < NEW:
            i['why'] = 'No use found yet, but it came here less than %d days ago. Give it time.' % NEW
        elif early:
            i['why'] = 'No use found yet, but there are too few saved sessions here to judge.'
        else:
            i.update(verdict='CUT', why='No use found%s. It still loads every session.' % unused_for)

    # Skills
    twins, dropped = collections.defaultdict(list), 0
    for s in use['skills']:
        source, name = SOURCE.get(str(s.get('source', '')).lower(), 'other'), s['name']
        full = 'anthropic-skills:' + name if source == 'claude.ai' and not name.startswith('anthropic-skills:') else name
        row, hit = doctor.get(full) or doctor.get(name), saved['skill'].get(full) or saved['skill'].get(name)
        if row:
            count, last = row[0], row[1] + ' ago' if re.match(r'\d', row[1]) else row[1]
        else:
            count, last = (hit['n'], ago(hit['last'])) if hit else (0, '')
        found = files.get(('skill', source, name))
        if source == 'own':
            add('Built-in skill', name, s['tokens'], uses=count, last=last, id='skill:' + name, src=source,
                why='Comes with Claude Code. %s' % ('You use it.' if count else 'No use found%s. You can turn it off too.' % window))
            continue
        i = add('Skill', name, s['tokens'], uses=count, last=last, id='skill:' + name, src=source)
        judge(i, found)
        text = found[1] if found else ''
        i['bare'] = s['tokens'] < SMALL and (len(text) > 90 or not found)
        dropped += i['bare']
        if source == 'plugin':
            i['plugin'] = name.split(':')[0]
        elif i['verdict'] == 'KEEP' and s['tokens'] > LONG_SKILL and source in ('user', 'project'):
            i.update(verdict='FIX', save=s['tokens'] - 100, why='Its description is long. Claude reads it every session.',
                     how='Ask Claude to shorten the description to one or two sentences.', id='')
        if len(text) > 40:
            twins[text].append(i)
    for same in twins.values():         # the same skill twice: the one used most stays
        same.sort(key=lambda i: (i['plugin'] == '', -(i['uses'] or 0)))
        for i in same[1:]:
            if not i['plugin']:
                i.update(verdict='CUT', save=0, id='skill:' + i['name'], how='', why='The same skill as %s. One is enough.' % same[0]['name'])

    # MCP servers. The desktop app saves a connector under an id instead of its name:
    # the id is this server when it is the only one that has all those tools.
    keys = {s['name']: 'mcp__%s__' % re.sub(r'[^A-Za-z0-9_-]', '_', s['name']) for s in servers}
    owner = lambda tool: max((k for k in keys.values() if tool.startswith(k)), key=len, default='')
    tools, calls, coded = collections.defaultdict(list), collections.defaultdict(list), collections.defaultdict(dict)
    for t in use['mcp_tools']:
        tools[owner(t['name'])].append(t['name'][len(owner(t['name'])):])
    for full, u in saved['mcp'].items():
        server, _, tool = full[5:].partition('__')
        if UUID.match(server):
            coded[server][tool] = u
        else:
            calls[owner(full)].append(u)
    for used in coded.values():
        fits = [k for k in tools if set(used) <= set(tools[k])]
        if len(fits) == 1:
            calls[fits[0]] += used.values()
    for s in servers:
        key = keys[s['name']]
        got = calls[key]
        i = add('MCP server', re.sub(r'^(claude\.ai |plugin:)', '', s['name']), costs.get(s['name']), uses=sum(g['n'] for g in got),
                last=ago(max([g['last'] for g in got] or [''])), id='server:' + s['name'], tools=sorted(tools.get(key, [])), about=s['name'] in guessed,
                src='claude.ai' if s['name'].startswith('claude.ai ') else 'plugin' if s['name'].startswith('plugin:') else 'user',
                plugin=s['name'].split(':')[1] if s['name'].startswith('plugin:') else '')
        if s.get('status') == 'connected':
            judge(i, None, window)
        else:
            waits = 'auth' in str(s.get('status'))
            i.update(verdict='FIX' if i['uses'] else 'CUT', why='It %s, so Claude cannot use it%s.' % ('waits for you to sign in' if waits else 'did not start', '' if i['uses'] else ', and no use was found'),
                     how='Type /mcp, pick it and %s, or turn it off.' % ('sign in' if waits else 'reconnect'))

    # Agents
    for a in use['agents']:
        source, name = SOURCE.get(str(a.get('source', '')).lower(), 'other'), a['agent_type']
        if source == 'own':
            continue
        hit = saved['agent'].get(name)
        i = add('Agent', name, a['tokens'], uses=hit['n'] if hit else 0, last=ago(hit['last']) if hit else '', id='agent:' + name if source in ('user', 'project') else '',
                src=source, plugin=name.split(':')[0] if source == 'plugin' else '')
        judge(i, files.get(('agent', source, name)), window)

    # What a skill in use or a memory file calls by name stays: turning it off would break that.
    texts = [('your ' + os.path.basename(m['path']), read(m['path'])) for m in use['memory_files']]
    every = [('your skill ' + k[2], read(v[0])) for k, v in files.items() if k[0] == 'skill']       # an agent often belongs to a skill
    for i in items:
        found = files.get(('skill', i['src'], i['name'])) if i['kind'] == 'Skill' and i['uses'] else None
        if found:
            texts.append(('your skill ' + i['name'], read(found[0])))
    for i in items:
        if i['verdict'] == 'CUT' and not i['uses'] and i['kind'] in ('Skill', 'Agent') and not i['why'].startswith('The same'):
            word = re.escape(i['name'])
            named = re.compile(r'(?<![\w/.~-])/%s(?![\w/-])|`/?%s`' % (word, word) + (r'|(?<![\w-])%s(?![\w-])' % word if '-' in i['name'] else ''))
            by = next((who for who, text in (texts + every if i['kind'] == 'Agent' else texts) if named.search(text)), None)
            if by:
                i.update(verdict='KEEP', why='No use found, but %s names it.' % by)

    # A plugin goes off as a whole, so its parts get one verdict.
    ids = {p['name']: p for p in plugins}
    whole = []
    for name in sorted({i['plugin'] for i in items if i['plugin']}):
        parts = [i for i in items if i['plugin'] == name]
        used = [k for k, v in doctor.items() if k.startswith(name + ':') and v[0]] or [i for i in parts if i['uses']]
        path = Path(ids[name]['path']) if name in ids else None
        silent = bool(path and ((path / 'hooks').is_dir() or (path / '.lsp.json').exists()))
        for i in parts:
            i['id'] = ''
            if i['verdict'] == 'CUT' and (used or silent or not path):
                i.update(verdict='KEEP', why='No use found, but it is part of the plugin %s, %s. A plugin can only go off as a whole.' % (name, 'which you use' if used else 'which also works in the background'))
        if path and any(i['verdict'] == 'CUT' for i in parts):
            whole.append((name, parts))
            for i in parts:
                i.update(id='plugin:' + ids[name]['source'], how='Part of the plugin %s: turn off the plugin in /plugin.' % name)

    # Memory files
    seen, notes = {'same': {}, 'bags': []}, []
    for m in use['memory_files']:
        text, checks = read(m['path']), check_file(m['path'], seen)
        lines = len(text.splitlines())
        sure = [c for c in checks if c[2]]
        long_ = m['tokens'] > LONG_FILE or lines > LONG_LINES
        i = add('Memory file', tilde(m['path']), m['tokens'], uses='always', path=m['path'], lines=lines, checks=[c[:4] for c in sure], type=m.get('type', ''))
        i['why'] = ' '.join(['It is long: %s.' % many(lines, 'line')] * long_ + ['%s to repair.' % many(len(sure), 'line')] * bool(sure)) or 'Short, and the script found nothing broken.'
        if long_ or sure:
            i.update(verdict='FIX', how='Ask Claude to show you a better version. It makes a backup first.')
            i['save'] = sum(len(text.splitlines()[c[0] - 1]) // 4 for c in sure if c[1] == 'double')
        notes += [(m['path'],) + c for c in checks]

    hooks = max(0, use['total_tokens'] - base0['total_tokens'])
    if hooks > 5:
        add('Start-up hook', 'SessionStart hooks', hooks, uses='always', why='Text your hooks or plugins add at the start of each session.', how='See /hooks.')

    # Old lines in the skills that are really used
    skill_notes = []
    for i in items:
        found = files.get(('skill', i['src'], i['name'])) if i['kind'] == 'Skill' and i['uses'] and i['src'] in ('user', 'project') else None
        if found:
            c = [x for x in check_file(found[0], None) if x[1] in ('old', 'secret') or x[1] == 'dead' and x[2] and re.match(r'points at (~|/|\w:)', x[3])]
            if c:
                skill_notes.append((found[0], c))

    for i in items:
        if i['verdict'] == 'CUT':
            i['save'] = i['tokens'] or 0
            if not i['how']:
                i['how'] = {'Skill': 'Turn it off in /skills. You can still type /%s.' % i['name'], 'MCP server': 'Turn it off in /mcp.', 'Agent': 'Ask Claude to park it.'}[i['kind']]
    return finish(use, init, items, doctor, cover, whole, notes, skill_notes, dropped)


def settings_off(items):
    """The settings that turn all these items off."""
    out = {'skillOverrides': {}, 'deniedMcpServers': [], 'enabledPlugins': {}}
    for i in items:
        kind, _, name = i['id'].partition(':')
        if kind == 'skill':
            out['skillOverrides'][name] = 'user-invocable-only'
        elif kind == 'server':
            out['deniedMcpServers'].append({'serverName': name})
        elif kind == 'plugin':
            out['enabledPlugins'][name] = False
    return {k: v for k, v in out.items() if v}


def finish(use, init, items, doctor, cover, whole, notes, skill_notes, dropped):
    """Measure what all cuts together save, then make the short list, biggest win first."""
    total = use['total_tokens']
    cuts = [i for i in items if i['verdict'] == 'CUT']
    parked = sum(i['tokens'] for i in cuts if i['kind'] == 'Agent' and not i['plugin'])
    settings, after, back = settings_off(cuts), total, 0
    if settings:
        trial = context(settings)[0]
        if trial:
            after = total - max(0, gain(use, trial))
            before = {s['name']: s['tokens'] for s in use['skills']}
            back = sum(s['tokens'] >= SMALL > before.get(s['name'], SMALL) for s in trial['skills'])
        else:
            after = total - sum(i['save'] for i in cuts) + parked
    after -= parked
    saved = max(0, total - after)

    todo = []
    def do(title, tokens, text, how, names=(), ids=(), rank=None):
        todo.append({'title': title, 'tokens': tokens, 'text': text, 'how': how, 'names': list(names), 'ids': list(ids), 'rank': tokens if rank is None else rank})
    in_plugin = [i for _, parts in whole for i in parts]
    for name, parts in whole:
        t = sum(i['tokens'] or 0 for i in parts)
        do('Turn off the plugin %s' % name, t, 'No use found for any of its parts.', 'Type /plugin and disable it.', [i['name'] for i in parts], [parts[0]['id']])
    group = sorted([i for i in cuts if i['kind'] == 'MCP server' and i not in in_plugin], key=lambda i: -(i['tokens'] or 0))
    if len(group) > 4:
        do('Turn off %d MCP servers' % len(group), sum(i['tokens'] or 0 for i in group), 'No use found for any of them, but they load every session.', 'Type /mcp, pick them, disable them.', [i['name'] for i in group], [i['id'] for i in group])
    else:
        for i in group:
            do('Turn off the MCP server %s' % i['name'], i['tokens'] or 0, i['why'], 'Type /mcp, pick it, disable it.', ids=[i['id']])
    group = [i for i in cuts if i['kind'] == 'Skill' and i not in in_plugin]
    if group:
        others = sum(i['save'] for i in cuts if i not in group)
        t = max(0, saved - others)
        text = 'No recent use found, or a double. You can still type their names to run them.'
        if back or dropped and t < sum(i['save'] for i in group) / 2:
            text += ' Your skill list is full, so Claude Code fills the free room with descriptions it had to drop%s.%s' % (
                ' (%s)' % ('1 comes back' if back == 1 else '%d come back' % back) if back else '', ' That saves few tokens, but Claude finds those skills again.' if t < sum(i['save'] for i in group) / 2 else '')
        do('Turn off %s' % many(len(group), 'skill'), t, text, 'Type /skills and set them to "user-only".', [i['name'] for i in group], [i['id'] for i in group], rank=max(t, 40 * back))
    group = [i for i in cuts if i['kind'] == 'Agent' and i not in in_plugin]
    if group:
        do('Park %s' % many(len(group), 'agent'), sum(i['tokens'] for i in group), 'No use found in the last %d days, and no skill or memory file of yours names them.' % max(1, cover['span']), 'Ask Claude: it moves the file to a side folder.', [i['name'] for i in group], [i['id'] for i in group])
    for i in items:
        if i['kind'] == 'Memory file' and i['verdict'] == 'FIX':
            do(('Shorten %s' if i['tokens'] > LONG_FILE or i['lines'] > LONG_LINES else 'Repair lines in %s') % i['name'], None if i['save'] == 0 or i['tokens'] > LONG_FILE or i['lines'] > LONG_LINES else i['save'], '%s It costs %s tokens every session. What you save is what you cut.' % (i['why'], short(i['tokens'])), i['how'], rank=max(i['save'], i['tokens'] // 4 if i['tokens'] > LONG_FILE or i['lines'] > LONG_LINES else 5))
    group = [i for i in items if i['kind'] == 'Skill' and i['verdict'] == 'FIX']
    if group:
        t = sum(i['save'] for i in group)
        do('Shorten the description of %s' % many(len(group), 'skill'), None if dropped else t, 'Over %d tokens each. %s' % (LONG_SKILL, 'That frees about %s tokens in your full skill list for the others.' % short(t) if dropped else 'About 100 is enough.'),
           'Ask Claude for shorter ones.', [i['name'] for i in sorted(group, key=lambda i: -i['tokens'])], rank=min(t // 2, 100) if dropped else t)
    for i in items:
        if i['kind'] == 'MCP server' and i['verdict'] == 'FIX':
            do('Repair the MCP server %s' % i['name'], None, i['why'], i['how'], rank=1)
    todo.sort(key=lambda t: -t['rank'])

    order = {'CUT': 0, 'FIX': 1, 'KEEP': 2}
    items.sort(key=lambda i: (i['kind'] == 'Built-in skill', order[i['verdict']], -(i['tokens'] or 0)))
    built_in = [i for i in items if i['kind'] == 'Built-in skill']
    today = datetime.date.today()
    return {'total': total, 'room': use['raw_max_tokens'], 'yours': sum(i['tokens'] or 0 for i in items if i not in built_in), 'builtin': sum(i['tokens'] for i in built_in),
            'after': after, 'saved': saved, 'back': back, 'dropped': dropped, 'todo': todo, 'items': items, 'counted': bool(doctor), 'cover': cover, 'days': max(1, cover['span']), 'small': SMALL,
            'free': sorted(k for k, v in doctor.items() if not v[2]), 'notes': notes, 'skill_notes': skill_notes, 'style': init.get('output_style') or 'default',
            'missed': not_loaded([m['path'] for m in use['memory_files']]), 'app': 'desktop' in os.environ.get('CLAUDE_CODE_ENTRYPOINT', ''), 'date': '%d %s' % (today.day, today.strftime('%B %Y')), 'folder': tilde(Path.cwd())}


# ---------- telling ----------

def write_page(d, out):
    data = {k: v for k, v in d.items() if k not in ('notes', 'skill_notes', 'missed')}
    page = read(Path(__file__).with_name('page.html')).replace('/*DATA*/null', json.dumps(data).replace('<', '\\u003c'))
    for p in (Path(out).expanduser(), Path(tempfile.gettempdir()) / 'claude-map.html'):
        try:
            p.write_text(page, encoding='utf-8')
            return p.resolve()
        except OSError:
            pass
    return None


def coverage(d):
    c = d['cover']
    if not c['files']:
        return 'no saved sessions on this computer yet'
    return '%s saved on this computer since %s%s' % (many(c['read'], 'session file'), c['since'], '' if c['read'] == c['files'] else ' (the newest ones; %d older ones were skipped to stay fast)' % (c['files'] - c['read']))


def report(d, page):
    say = print
    say('TOTAL: %s tokens load before you type, %.0f%% of %s. Measured in %s.' % (short(d['total']), 100 * d['total'] / d['room'], short(d['room']), d['folder']))
    say('YOURS: %s. Claude Code\'s own: %s, of which %s are its built-in skills.' % (short(d['yours']), short(max(0, d['total'] - d['yours'])), short(d['builtin'])))
    if not any(i['verdict'] == 'CUT' for i in d['items']):
        say('NOTHING TO CUT.')
    else:
        say('ALL CUTS TOGETHER: %s -> %s, saves %s tokens (%.1f%%), measured with everything marked CUT off.' % (short(d['total']), short(d['after']), short(d['saved']), 100 * d['saved'] / d['total']))
    say('\nDO THESE FIRST')
    for n, t in enumerate(d['todo'], 1):
        say('%d. %s. Saves: %s. %s How: %s' % (n, t['title'], 'depends on what you cut' if t['tokens'] is None else 'hardly any tokens' if t['tokens'] < 10 else short(t['tokens']) + ' tokens', t['text'], t['how']))
        if t['names']:
            say('   names: %s%s' % (', '.join(t['names'][:60]), ' and %d more, see the page' % (len(t['names']) - 60) if len(t['names']) > 60 else ''))
        if t['ids'] and not t['ids'][0].startswith(('skill:', 'agent:')):
            say('   id: %s' % ' '.join('"%s"' % i for i in t['ids'][:60]))
    if not d['todo']:
        say('Nothing. This setup is lean.')
    try:
        LAST.write_text(json.dumps([t['ids'] for t in d['todo']], ensure_ascii=False), encoding='utf-8')
    except OSError:
        pass
    for kind in ('Skill', 'MCP server', 'Memory file', 'Agent', 'Start-up hook', 'Built-in skill'):
        group = sorted([i for i in d['items'] if i['kind'] == kind], key=lambda i: -(i['tokens'] or 0))
        count = collections.Counter(i['verdict'] for i in group)
        if not group and kind in ('Agent', 'Start-up hook', 'Built-in skill'):
            continue
        say('\n%sS: %d, %s tokens%s' % (kind.upper(), len(group), short(sum(i['tokens'] or 0 for i in group)), ' (%s)' % ', '.join('%d %s' % (count[v], v) for v in ('CUT', 'FIX', 'KEEP') if count[v]) if group else ''))
        for i in group[:12 if kind in ('MCP server', 'Memory file') else 5]:
            uses = 'loads every time' if i['uses'] == 'always' else 'no count' if i['uses'] is None else 'no use found' if not i['uses'] else many(i['uses'], 'use') + (', last ' + i['last'] if i['last'] else '')
            say('  %s %s: %s%s tokens, %s%s' % (i['verdict'], i['name'], 'about ' if i.get('about') else '', short(i['tokens']), uses, ', %s' % many(len(i['tools']), 'tool') if i.get('tools') else ''))
        if len(group) > 12 or len(group) > 5 and kind not in ('MCP server', 'Memory file'):
            say('  ... the rest is on the page')
        used = sorted([i for i in group if isinstance(i['uses'], int) and i['uses']], key=lambda i: -i['uses'])[:3]
        if used and kind in ('Skill', 'Built-in skill'):
            say('  most used: %s' % ', '.join('%s (%s%s)' % (i['name'], many(i['uses'], 'use'), ', last ' + i['last'] if i['last'] else '') for i in used))
    if d['dropped']:
        say('\nSKILL LIST IS FULL: %d skills lost their description, so Claude sees only their names.' % d['dropped'])
    if d['free']:
        say('%d more skills cost nothing until you type their name.' % len(d['free']))
    if d['style'].lower() not in ('default', 'none', 'null'):
        say('Output style "%s" is on. It is part of the system prompt.' % d['style'])

    texts = {}
    def quote(path, n):
        texts.setdefault(path, read(path).splitlines())
        return SECRET.sub('[hidden]', texts[path][n - 1].strip())[:200]
    say('\nLINES TO CHECK in the memory files (sure = the script is certain, look = read it and decide)')
    for path, n, kind, sure, text in d['notes'][:40]:
        say('  %s %s:%d %s' % ('sure' if sure else 'look', tilde(path), n, text))
    say('  %s' % ('none found by the script' if not d['notes'] else '%d more' % (len(d['notes']) - 40) if len(d['notes']) > 40 else 'end of list'))
    if d['skill_notes']:
        say('LINES TO CHECK in skills you use (the line stands behind the |)')
        for path, checks in sorted(d['skill_notes'], key=lambda s: -len(s[1]))[:5]:
            for c in checks[:4]:
                say('  look %s:%d %s | %s' % (tilde(path), c[0], c[3], quote(path, c[0])))
    for p in d['missed']:
        say('NOT LOADED: %s is here, but Claude Code did not load it, so it is not in the numbers. Tell the user. See claudeMdExcludes in the settings.' % tilde(p))
    off = turned_off()
    if off:
        say('\nALREADY OFF: %d (%s%s)' % (len(off), ', '.join(off[:10]), ', ...' if len(off) > 10 else ''))
    say('\nCOUNTS COVER: skills %s; servers, agents and built-in skills: %s.' % ('from /skill-doctor, this computer only' if d['counted'] else 'from Claude Code\'s own counter on this computer and the saved sessions', coverage(d)))
    if d['app']:
        say('DESKTOP APP: the app adds its own tools and connectors to a session. They are not in these numbers. Its connectors go off in the app, under Customize > Connectors.')
    say('PAGE: %s' % (page or 'could not be written, give the answer in the chat only'))
    memory = [i for i in d['items'] if i['kind'] == 'Memory file']
    if memory:
        parts = memory_parts([i['path'] for i in memory])
        if len(parts) == 1 and len(parts[0]) < 14000:
            say('\nMEMORY FILES WITH LINE NUMBERS\n' + parts[0])
        else:
            say('NEXT: read the memory files with --read 1%s.' % (' to --read %d' % len(parts) if len(parts) > 1 else ''))


def memory_parts(paths):
    parts, now = [], ''
    for p in paths:
        now += '\n=== %s\n' % tilde(p)
        for n, line in enumerate(read(p).splitlines(), 1):
            if line.strip():
                row = '%d: %s\n' % (n, SECRET.sub('[hidden]', line))
                if len(now) + len(row) > PART:
                    parts.append(now)
                    now = '=== %s, goes on\n' % tilde(p)
                now += row[:PART]
    return parts + [now]


# ---------- turning things off and on ----------

def load_settings(path):
    if not path.exists():
        return {}
    try:
        d = json.loads(read(path) or '{}')
    except ValueError:
        sys.exit('STOP: %s is not valid JSON, so nothing was changed. Repair that file first.' % tilde(path))
    if not isinstance(d, dict):
        sys.exit('STOP: %s does not look like a settings file, so nothing was changed.' % tilde(path))
    return d


def backup(path):
    BACKUPS.mkdir(parents=True, exist_ok=True)
    stem = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-') + Path(path).parent.name.lstrip('.') + '-' + Path(path).name
    to = BACKUPS / stem
    n = 1
    while to.exists():
        to, n = BACKUPS / ('%d-%s' % (n, stem)), n + 1
    shutil.copy2(str(path), str(to))
    return to


def save_settings(path, d):
    path = Path(os.path.realpath(str(path)))        # a linked settings file stays a link
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        print('Backup: %s' % tilde(backup(path)))
    fd, tmp = tempfile.mkstemp('.json', 'map-', str(path.parent))
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(json.dumps(d, indent=2, ensure_ascii=False) + '\n')
    if path.exists():
        shutil.copymode(str(path), tmp)
    os.replace(tmp, str(path))


def turned_off():
    out = []
    try:
        d = json.loads(read(SETTINGS) or '{}')
        out += ['skill:' + k for k, v in d.get('skillOverrides', {}).items() if v in ('off', 'user-invocable-only')]
        out += ['server:' + s['serverName'] for s in d.get('deniedMcpServers', []) if s.get('serverName')]
        out += ['plugin:' + k for k, v in d.get('enabledPlugins', {}).items() if v is False]
    except (ValueError, AttributeError, TypeError):
        pass
    return out + ['agent:' + p.stem for p in sorted((PARKED / 'agents').glob('*.md'))]


def switch(targets, on):
    """Turn things off or on. Nothing is deleted: settings get a backup, an agent file moves to a side folder."""
    if any(t.isdigit() for t in targets):       # numbers of the last report
        try:
            last = json.loads(read(LAST))
            repairs = [t for t in targets if t.isdigit() and not (int(t) and last[int(t) - 1])]
            targets = [i for t in targets for i in (last[int(t) - 1] if t.isdigit() else [t])]
        except (ValueError, IndexError):
            sys.exit('STOP: that number is not in the last report, so nothing was changed. Type /map for a new one.')
        if repairs:
            print('Not turned off: %s. That is a repair, which Claude does by hand after a yes.' % ', '.join(repairs))
    if not targets:
        return
    d, changed, before = load_settings(SETTINGS), False, context({'disableAllHooks': True})[0]
    files, moves, done = index_files([]), [], []
    known = {s['name'] for s in before['skills']} if before else None
    for t in dict.fromkeys(targets):        # check every target first, so a wrong one changes nothing
        kind, _, name = t.partition(':')
        if kind not in ('skill', 'server', 'plugin', 'agent') or not name:
            sys.exit('STOP: "%s" is not a target, so nothing was changed. Use skill:NAME, server:NAME, plugin:NAME or agent:NAME.' % t)
        if kind == 'plugin' and '@' not in name:
            full = [k for k in d.get('enabledPlugins', {}) if k.split('@')[0] == name]
            if len(full) != 1:
                sys.exit('STOP: write the plugin as name@marketplace. Nothing was changed.')
            name = full[0]
        if kind == 'agent':
            park = PARKED / 'agents' / (re.sub(r'[^\w.-]', '_', name) + '.md')
            log = park.with_suffix('.from')
            if on:
                if not park.exists():
                    sys.exit('STOP: no parked agent "%s".' % name)
                home = Path(read(log).strip() or str(CONFIG / 'agents' / park.name))
                if home.exists():
                    sys.exit('STOP: %s exists already, so the parked agent stays where it is.' % tilde(home))
                moves.append((park, home, None))
            else:
                found = files.get(('agent', 'project', name)) or files.get(('agent', 'user', name))
                if not found or park.exists():
                    sys.exit('STOP: no agent file for "%s"%s.' % (name, ', or it is parked already' if park.exists() else ''))
                moves.append((Path(found[0]), park, log))
        else:
            changed = True
            if kind == 'skill':
                if not on and known is not None and name not in known:
                    sys.exit('STOP: Claude Code loads no skill "%s", so nothing was changed.' % name)
                o = d.setdefault('skillOverrides', {})
                o.pop(name, None) if on else o.update({name: 'user-invocable-only'})
            elif kind == 'plugin':
                d.setdefault('enabledPlugins', {})[name] = bool(on)
            else:
                rest = [s for s in d.get('deniedMcpServers', []) if s != {'serverName': name}]
                d['deniedMcpServers'] = rest if on else rest + [{'serverName': name}]
        done.append(t)
    for k in ('skillOverrides', 'deniedMcpServers'):
        if k in d and not d[k]:
            del d[k]
    if changed:
        save_settings(SETTINGS, d)
    for old, new, log in moves:
        new.parent.mkdir(parents=True, exist_ok=True)
        if log:
            log.write_text(str(old), encoding='utf-8')
        shutil.move(str(old), str(new))
    print('%s: %s' % ('ON' if on else 'OFF', ', '.join(done)))
    use = context({'disableAllHooks': True})[0]
    if use and before:
        saved = gain(before, use)
        print('A new session starts with %s tokens now, it was %s.' % (short(before['total_tokens'] - saved), short(before['total_tokens'])))
        shown = {s['name'] for s in use['skills']}
        stuck = [t for t in done if not on and t.startswith('skill:') and t[6:] in shown]
        if stuck:
            print('STILL ON: %s. Another settings file turns it on, so use /skills for it.' % ', '.join(stuck))
    print('To undo: --%s %s' % ('off' if on else 'on', ' '.join('"%s"' % t for t in done)))


def main():
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument('--read', nargs='?', const=1, type=int)
    ap.add_argument('--off', nargs='+')
    ap.add_argument('--on', nargs='+')
    ap.add_argument('--backup')
    ap.add_argument('--out', default=str(HOME / 'claude-map.html'))
    ap.add_argument('--no-open', action='store_true')
    a = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    if a.off or a.on:
        return switch(a.off or a.on, bool(a.on))
    if a.backup:
        if not os.path.isfile(os.path.expanduser(a.backup)):
            sys.exit('STOP: no file %s.' % a.backup)
        return print('Backup: %s' % tilde(backup(os.path.expanduser(a.backup))))
    if a.read:
        use, _ = context({'disableAllHooks': True})
        parts = memory_parts([m['path'] for m in use['memory_files']] if use else [])
        if a.read > len(parts):
            sys.exit('There is no part %d.' % a.read)
        return print('Part %d of %d\n%s' % (a.read, len(parts), parts[a.read - 1]))
    d = collect()
    page = write_page(d, a.out)
    report(d, page)
    if page and not a.no_open:
        try:
            webbrowser.open(page.as_uri())
        except Exception:
            print('The browser did not open. Open the page by hand.')
