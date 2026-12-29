#!/usr/bin/env python3
'''One hook script for two events. It picks the behaviour from `hook_event_name` in its input.

PermissionRequest(Bash): deny a prompt raised by Claude Code's built-in safety checks, so the agent
rewrites the command at once and no session waits on a prompt. These prompts carry no
`permission_suggestions`; an ordinary prompt, which an allow rule can answer, lists some and is
left alone. The checks also hold commands with no `rm` (anthropics/claude-code#104925), so the
deny message depends on whether the command runs `rm`. It applies on the main thread and in
subagents. On any error it prints nothing and the normal prompt is shown. Each request is
appended to `LOG_PATH`.

PreToolUse(Bash), and any other event: block `rm` (also `rmdir`, `unlink`, `find -delete`,
`find -exec rm`) when a target path is outside the current repo.

The repo is the git toplevel of `$CLAUDE_PROJECT_DIR`. Everything below it is allowed,
including nested git repos. The repo root directory itself and everything above it or
beside it is blocked. `EXTRA_ALLOWED` lists directories outside the repo that stay allowed.

Every command is parsed with a small shell lexer, not a regex. There is no quick filter.
The lexer follows quotes (`$'...'` escapes are decoded), heredocs, here-strings, comments,
redirects, `$(...)`, subshells, `cd`, variable assignments, `for` loops, wrappers (`sudo`,
`env`, `env -S`, `timeout`, `xargs`, ...), `bash -c '...'` (also ksh, ash, fish) and `eval`.
A path that cannot be worked out (unknown variable, command substitution) is blocked.
An unquoted variable whose value has whitespace is blocked: bash would split it into words.
A glob in a directory part is also tried against the real directories, to follow symlinks.
`NAME=value cmd` does not change the variables that `cmd` sees or that later commands see.
`cd -`, `cd` with `CDPATH` set, `printf -v`, `mapfile`, `getopts` and `unset` make state unknown.
A script that cannot be worked out (`eval "$x"`, `bash -c "$x"`) is scanned as written.
`rm` run by `xargs`, `parallel` or `find -exec` of another command is always blocked:
its paths exist only at run time.
Nesting deeper than MAX_DEPTH is blocked.
If the parser itself fails on a command, the command is blocked.
'''
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

EXTRA_ALLOWED = (f'/tmp/claude-{os.getuid()}',)
LOG_PATH      = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude') / 'hooks' / 'state' / 'rm-guard.log'
MAX_DEPTH     = 8
MAX_EXPANSION = 256

Part = tuple[str, str]   # (kind, text); kind is raw, dq, sq or sub
Word = list[Part]

HEREDOC_RE   = re.compile(r'\d*<<(-?)(?!<)')
REDIR_RE      = re.compile(r'\d*(?:&>>|&>|>>|>&|<<<|<&|<>|>\||>|<)')
PLAIN_RE      = re.compile(r'''[^\s\\'"$`<>;&|()]+''')
DQ_PLAIN_RE   = re.compile(r'[^"\\$`]+')
ANSI_BODY_RE  = re.compile(r"((?:[^'\\]|\\.)*)'?", re.S)
PAREN_SKIP_RE = re.compile(r'''\\.|'[^']*'|"(?:[^"\\]|\\.)*"''', re.S)
VAR_RE        = re.compile(r'\$(?:(\w+)|\{(\w+)\})')
BRACE_RE      = re.compile(r'\{([^{}]*,[^{}]*)\}')
ASSIGN_RE     = re.compile(r'([A-Za-z_]\w*)=')
SHELL_C_RE    = re.compile(r'-[a-zA-Z]*c[a-zA-Z]*$')
ANSI_ESC_RE   = re.compile(r'\\(x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|U[0-9a-fA-F]{1,8}|[0-7]{1,3}|c\\\\|c[\s\S]|.)', re.S)
GLOB_RE       = re.compile(r'[*?\[]')
FIND_OPT_RE   = re.compile(r'-(?:[HLP]|O\d*)$')

ANSI_SIMPLE = {
    'n': '\n', 't': '\t', 'r': '\r', 'a': '\a', 'b': '\b', 'e': '\x1b', 'E': '\x1b',
    'f': '\f', 'v': '\v', '\\': '\\', "'": "'", '"': '"', '?': '?',
}
RM_GATE_MESSAGE = (
    'Denied automatically by the rm-guard hook: this command met Claude Code\'s built-in rm safety check, '
    'and nobody will be asked to approve it. Retry now with `rm` as its own direct command: '
    'literal absolute paths, no `cd`/`pushd` earlier in the same command, '
    'no variables or `$(...)` in the rm paths, and not inside `bash -c`, `eval`, `xargs` or a loop. '
    'Run the rest of the original command as a separate Bash call. Do not stop and do not ask the user.'
)
PARSE_GATE_MESSAGE = (
    'Denied automatically by the rm-guard hook: Claude Code could not parse this command safely '
    '(it cannot rule out a dangerous removal), and nobody will be asked to approve it. Retry now as simpler commands: '
    'no subshell `( )` nested inside `$( )`, no long heredoc in the command (write the script with the Write tool '
    'and run it by path), and split compound commands into separate Bash calls. Do not stop and do not ask the user.'
)

OPERATORS    = ('&&', '||', ';;', '|&', ';', '|', '&', '(', ')')
KEYWORDS     = {'if', 'then', 'else', 'elif', 'fi', 'do', 'done', 'while', 'until', '!', '{', '}', 'time'}
RM_NAMES     = {'rm', 'rmdir', 'unlink'}
SHELL_NAMES  = {'bash', 'sh', 'zsh', 'dash', 'ksh', 'ash', 'fish'}
DECLARATIONS = {'export', 'local', 'declare', 'readonly', 'typeset'}
FIND_EXECS   = {'-exec', '-execdir', '-ok', '-okdir'}
WRAPPER_ARG_OPTS: dict[str, set[str]] = {
    'sudo':    {'-u', '-g', '-h', '-p', '-C', '-D', '-R', '-T',
                '--user', '--group', '--host', '--prompt', '--chdir', '--role', '--type'},
    'env':     {'-u', '-C', '-S', '--unset', '--chdir'},
    'nice':    {'-n', '--adjustment'},
    'ionice':  {'-c', '-n', '-p'},
    'timeout': {'-s', '-k', '--signal', '--kill-after'},
    'stdbuf':  {'-i', '-o', '-e'},
    'xargs':   {'-I', '-n', '-P', '-L', '-d', '-a', '-E', '-s',
                '--max-args', '--max-procs', '--max-lines', '--delimiter', '--arg-file', '--eof', '--max-chars'},
    'command': set(),
    'builtin': set(),
    'exec':    {'-a'},
    'nohup':   set(),
    'parallel': {'-j', '--jobs', '-a', '--arg-file', '-I', '-n', '-N', '-L', '-S', '--sshlogin', '--colsep', '-d', '--delimiter'},
}
PIPES = ('|', '|&')
SCRIPT_RUNNERS = {*SHELL_NAMES, 'eval', 'source', '.'}
SAME_SHELL_WRAPPERS = {'command', 'builtin'}
STDIN_FED = {'xargs', 'parallel'}   # they build the arguments at run time, so rm under them is banned


@dataclass
class Heredoc:
    'A heredoc body, or the word of a here-string'
    body: str = ''


def ansi_escape(match: re.Match[str]) -> str:
    esc = match.group(1)
    try:
        if len(esc) > 1 and esc[0] in 'xuU':
            return chr(int(esc[1:], 16))
        if esc[0] in '01234567':
            return chr(int(esc, 8) & 0xFF)
        if len(esc) > 1 and esc[0] == 'c':   # a control character: \cA is 0x01, \c@ is NUL
            return chr(0x7F) if esc[1] == '?' else chr(ord(esc[1].upper()) & 0x1F)
    except ValueError:   # a code point beyond the Unicode range
        return match.group(0)
    return ANSI_SIMPLE.get(esc, match.group(0))


def ansi_decode(body: str) -> str:
    'Expand the backslash escapes of a `$...` string the way bash does'
    return ANSI_ESC_RE.sub(ansi_escape, body)


Token = str | Word | Heredoc   # a str token is an operator


def match_paren(src: str, open_idx: int) -> int:
    'Index of the `)` that closes the `(` at open_idx, or len(src) if there is none'
    depth, i = 0, open_idx
    while i < len(src):
        skipped = PAREN_SKIP_RE.match(src, i)
        if skipped:
            i = skipped.end()
            continue
        depth += (src[i] == '(') - (src[i] == ')')
        if depth == 0:
            return i
        i += 1
    return len(src)


class Lexer:
    'Splits shell source into words (lists of quoted/unquoted parts), operators and heredocs'

    def __init__(self, src: str) -> None:
        self.src        = src
        self.i          = 0
        self.tokens:  list[Token] = []
        self.word:    Word | None = None
        self.pending: list[tuple[str, bool, Heredoc]] = []
        self.drop_next  = False   # the next word is a redirect target
        self.want_delim = False   # the next word is a heredoc delimiter
        self.here_str   = False   # the next word is a here-string, kept as a heredoc body
        self.strip_tabs = False

    def run(self) -> list[Token]:
        while self.i < len(self.src):
            self.step()
        self.flush()
        return self.tokens

    def add(self, kind: str, text: str) -> None:
        if self.word is None:
            self.word = []
        if self.word and self.word[-1][0] == kind and kind != 'sub':
            self.word[-1] = (kind, self.word[-1][1] + text)
            return
        self.word.append((kind, text))

    def flush(self) -> None:
        word, self.word = self.word, None
        if word is None:
            return
        if self.want_delim:
            self.want_delim = False
            doc = Heredoc()
            self.pending.append((''.join(text for _, text in word), self.strip_tabs, doc))
            self.tokens.append(doc)
            return
        if self.here_str:
            self.here_str = False
            self.tokens.append(Heredoc(''.join(text for _, text in word)))
            return
        if self.drop_next:
            self.drop_next = False
            return
        self.tokens.append(word)

    def step(self) -> None:
        src, i = self.src, self.i
        c, two = src[i], src[i:i + 2]
        if self.word is None and self.lex_word_start():
            return
        if c == '\\':
            return self.lex_backslash()
        if c == "'":
            return self.lex_single(i + 1)
        if two == "$'":
            return self.lex_ansi(i + 2)
        if two == '$"':
            self.i += 1   # a locale string is an ordinary double-quoted string
            return self.lex_double()
        if c == '"':
            return self.lex_double()
        if two == '$(':
            return self.lex_sub(i + 1)
        if c == '`':
            return self.lex_backtick(i)
        if two == '${':
            return self.lex_brace_var()
        if c in ' \t':
            self.flush()
            self.i += 1
            return
        if c == '\n':
            return self.lex_newline()
        if c in '<>':
            return self.flush()   # the next step sees it at a word start
        if c in ';&|()':
            return self.lex_operator()
        plain = PLAIN_RE.match(src, i)
        text = plain.group() if plain else c
        self.add('raw', text)
        self.i += len(text)

    def lex_word_start(self) -> bool:
        'Comments, heredoc operators and redirects, which only start between words'
        src, i = self.src, self.i
        if src[i] == '#':
            end = src.find('\n', i)
            self.i = len(src) if end < 0 else end
            return True
        heredoc = HEREDOC_RE.match(src, i)
        if heredoc:
            self.strip_tabs, self.want_delim = bool(heredoc.group(1)), True
            self.i = heredoc.end()
            return True
        redirect = REDIR_RE.match(src, i)
        if redirect:
            self.here_str = redirect.group().endswith('<<<')
            self.drop_next = not self.here_str
            self.i = redirect.end()
            return True
        return False

    def lex_backslash(self) -> None:
        nxt = self.src[self.i + 1:self.i + 2]
        if nxt and nxt != '\n':
            self.add('sq', nxt)
        self.i += 2

    def lex_single(self, start: int) -> None:
        end = self.src.find("'", start)
        end = len(self.src) if end < 0 else end
        self.add('sq', self.src[start:end])
        self.i = end + 1

    def lex_ansi(self, start: int) -> None:
        body = ANSI_BODY_RE.match(self.src, start)
        assert body is not None   # the pattern matches the empty string
        self.add('sq', ansi_decode(body.group(1)).split('\x00', 1)[0])   # bash cuts the word at a NUL
        self.i = body.end()

    def lex_sub(self, open_idx: int) -> None:
        end = match_paren(self.src, open_idx)
        self.add('sub', self.src[open_idx + 1:end])
        self.i = end + 1

    def lex_backtick(self, start: int) -> None:
        end = self.src.find('`', start + 1)
        end = len(self.src) if end < 0 else end
        self.add('sub', self.src[start + 1:end])
        self.i = end + 1

    def lex_brace_var(self) -> None:
        end = self.src.find('}', self.i)
        end = len(self.src) - 1 if end < 0 else end
        self.add('raw', self.src[self.i:end + 1])
        self.i = end + 1

    def lex_double(self) -> None:
        src = self.src
        self.i += 1
        self.add('dq', '')
        while self.i < len(src) and src[self.i] != '"':
            self.lex_double_piece()
        self.i += 1

    def lex_double_piece(self) -> None:
        src, i = self.src, self.i
        c, nxt = src[i], src[i + 1:i + 2]
        if c == '\\' and nxt:
            if nxt in '$`"\\':
                self.add('sq', nxt)
            elif nxt != '\n':
                self.add('dq', c + nxt)
            self.i += 2
            return
        if c == '$' and nxt == '(':
            return self.lex_sub(i + 1)
        if c == '`':
            return self.lex_backtick(i)
        plain = DQ_PLAIN_RE.match(src, i)
        text = plain.group() if plain else c
        self.add('dq', text)
        self.i += len(text)

    def lex_newline(self) -> None:
        self.flush()
        self.tokens.append('\n')
        self.drop_next = self.here_str = False
        self.i += 1
        pending, self.pending = self.pending, []
        for delim, strip_tabs, doc in pending:
            doc.body = self.read_heredoc(delim, strip_tabs)

    def read_heredoc(self, delim: str, strip_tabs: bool) -> str:
        return '\n'.join(self.heredoc_lines(delim, strip_tabs))

    def heredoc_lines(self, delim: str, strip_tabs: bool) -> Iterator[str]:
        src = self.src
        while self.i < len(src):
            end = src.find('\n', self.i)
            end = len(src) if end < 0 else end
            line = src[self.i:end]
            self.i = end + 1
            if (line.lstrip('\t') if strip_tabs else line) == delim:
                return
            yield line

    def lex_operator(self) -> None:
        self.flush()
        self.drop_next = self.here_str = False
        op = next(op for op in OPERATORS if self.src.startswith(op, self.i))
        self.tokens.append(op)
        self.i += len(op)


@dataclass
class Shell:
    'The parts of shell state that decide which path an `rm` argument names'
    cwd:  str | None
    vars: dict[str, list[str] | None] = field(default_factory=dict)

    def copy(self) -> Shell:
        return Shell(cwd=self.cwd, vars=dict(self.vars))

    def lookup(self, name: str) -> list[str] | None:
        if name in self.vars:
            return self.vars[name]
        if name == 'PWD':
            return None if self.cwd is None else [self.cwd]
        value = os.environ.get(name)
        return None if value is None else [value]


def expand_braces(text: str) -> list[str]:
    group = BRACE_RE.search(text)
    if not group:
        return [text]
    head, tail = text[:group.start()], text[group.end():]
    return [out for alt in group.group(1).split(',') for out in expand_braces(head + alt + tail)]


def expand_vars(text: str, shell: Shell, split: bool = False) -> list[str] | None:
    '''Every value the text can take, or None if a `$` in it cannot be resolved.
    split: the text is unquoted, so a value with whitespace would become several words.'''
    results, pos = [''], 0
    for ref in VAR_RE.finditer(text):
        values = shell.lookup(ref.group(1) or ref.group(2))
        literal = text[pos:ref.start()]
        if values is None or '$' in literal:
            return None
        if split and any(ch.isspace() for value in values for ch in value):
            return None
        results = [r + literal + v for r in results for v in values]
        pos = ref.end()
    rest = text[pos:]
    if '$' in rest.rstrip('$') or len(results) > MAX_EXPANSION:
        return None
    return [r + rest for r in results]


def expand_part(kind: str, text: str, first: bool, shell: Shell) -> list[str] | None:
    if kind == 'sq':
        return [text]
    if kind == 'sub':
        return None
    if kind == 'raw' and first and text.startswith('~'):
        home = shell.lookup('HOME')
        if home is None or not (text == '~' or text.startswith('~/')):
            return None
        text = home[0] + text[1:]
    values = expand_vars(text, shell, split=kind == 'raw')
    if values is None or kind != 'raw':
        return values
    return [out for value in values for out in expand_braces(value)]


def expand(word: Word, shell: Shell) -> list[str] | None:
    'Every string the word can expand to, or None if that cannot be worked out'
    results = ['']
    for idx, (kind, text) in enumerate(word):
        values = expand_part(kind, text, idx == 0, shell)
        if values is None or len(results) * len(values) > MAX_EXPANSION:
            return None
        results = [r + v for r in results for v in values]
    return results


def literal(word: Word, shell: Shell) -> str | None:
    values = expand(word, shell)
    return values[0] if values is not None and len(values) == 1 else None


def assignment_target(word: Word) -> re.Match[str] | None:
    'The `NAME=` at the start of a word, or None if the word is not an assignment'
    kind, text = word[0] if word else ('', '')
    return ASSIGN_RE.match(text) if kind == 'raw' else None


def command_name(word: Word, shell: Shell) -> str:
    return os.path.basename(literal(word, shell) or '')


def show(word: Word) -> str:
    return ''.join(f'$({text})' if kind == 'sub' else text for kind, text in word)


def text_of(word: Word, shell: Shell) -> str:
    'The literal value of the word, or its source text when the value is not fixed'
    value = literal(word, shell)
    return show(word) if value is None else value


def resolve(path: str, cwd: str | None) -> str | None:
    '''Absolute path of the directory entry that rm would remove, or None if unknown.
    Symlinks in parent directories are followed. A final symlink is not: rm removes the link.'''
    if not os.path.isabs(path):
        if cwd is None:
            return None
        path = os.path.join(cwd, path)
    head, tail = os.path.split(path)
    if tail in ('', '.', '..'):
        return os.path.realpath(path)
    return os.path.join(os.path.realpath(head), tail)


def find_option_count(lits: list[str]) -> int:
    'How many words of find arguments are global options (-H -L -P -D arg -On) before the start paths'
    i = 0
    while i < len(lits):
        if FIND_OPT_RE.match(lits[i]):
            i += 1
        elif lits[i] == '-D':
            i += 2
        else:
            break
    return min(i, len(lits))


def glob_matches(path: str, cwd: str | None) -> Iterator[str]:
    'The paths a glob in a directory part of `path` matches now, to follow symlinked directories'
    if not os.path.isabs(path):
        if cwd is None:
            return
        path = os.path.join(cwd, path)
    head, tail = os.path.split(path)
    if not GLOB_RE.search(head):
        return
    for match in glob.glob(head)[:MAX_EXPANSION]:
        yield os.path.join(match, tail)


class Guard:
    'Walks the commands of a script and records every removal outside the allowed roots'

    def __init__(self, roots: list[str]) -> None:
        self.roots = [os.path.realpath(root) for root in roots]
        self.problems: list[str] = []
        self.prefixed = False   # the command being dispatched has NAME=value words in front
        self.fed_depth = 0   # above zero while scanning a command run by xargs, parallel or find -exec
        self.handlers = {
            'cd': self.do_cd, 'pushd': self.do_cd, 'popd': self.do_popd,
            'for': self.do_for, 'read': self.do_read, 'eval': self.do_eval,
            'find': self.do_find, 'printf': self.do_printf, 'getopts': self.do_getopts,
            'mapfile': self.do_mapfile, 'readarray': self.do_mapfile, 'unset': self.do_unset,
            **{name: self.do_rm for name in RM_NAMES},
            **{name: self.do_declare for name in DECLARATIONS},
        }

    def run(self, src: str, shell: Shell, depth: int = 0) -> None:
        if depth > MAX_DEPTH:
            self.problems.append('nesting too deep to check')
            return
        saved: list[Shell] = []
        words: list[Word] = []
        docs:  list[Heredoc] = []
        in_pipeline = False
        for token in [*Lexer(src).run(), ';']:
            if isinstance(token, Heredoc):
                docs.append(token)
                continue
            if not isinstance(token, str):
                words.append(token)
                continue
            piped = token in PIPES or in_pipeline   # each part of a pipeline runs in its own subshell
            part = shell.copy() if piped else shell
            self.command(words, docs, part, depth)
            self.distrust_changes(part, shell)
            in_pipeline = token in PIPES
            words, docs = [], []
            if token == '(':
                saved.append(shell.copy())
            if token == ')' and saved:
                outer = saved.pop()
                shell.cwd, shell.vars = outer.cwd, outer.vars

    def distrust_changes(self, part: Shell, shell: Shell) -> None:
        '''Mark as unknown what a pipeline part changed: the last part runs in the
        current shell under zsh and under bash with lastpipe, and in a subshell otherwise.'''
        if part.cwd != shell.cwd:
            shell.cwd = None
        for name, values in part.vars.items():
            if name not in shell.vars or shell.vars[name] != values:
                shell.vars[name] = None

    def command(self, words: list[Word], docs: list[Heredoc], shell: Shell, depth: int) -> None:
        for word in words:
            for kind, text in word:
                if kind == 'sub':
                    self.run(text, shell.copy(), depth + 1)
        stripped = self.strip_prefix(words, shell)
        self.prefixed = any(assignment_target(word) for word in words[:len(words) - len(stripped)])
        prefix, words = words[:len(words) - len(stripped)], stripped
        fed = external = False
        while words and command_name(words[0], shell) in WRAPPER_ARG_OPTS:
            wrapper = command_name(words[0], shell)
            fed = fed or wrapper in STDIN_FED
            external = external or wrapper not in SAME_SHELL_WRAPPERS
            words = self.skip_wrapper(wrapper, words[1:], shell)
        if not words:
            return
        if command_name(words[0], shell) in SCRIPT_RUNNERS:
            self.forget_prefix_vars(prefix, shell)
        if external:
            shell = shell.copy()   # a program started by sudo, env, timeout, ... cannot change this shell
        self.fed_depth += fed
        try:
            self.dispatch(words, docs, shell, depth)
        finally:
            self.fed_depth -= fed

    def forget_prefix_vars(self, prefix: list[Word], shell: Shell) -> None:
        'Mark as unknown the variables set by `NAME=value` in front of eval, source or a shell: its script sees them'
        for word in prefix:
            target = ASSIGN_RE.match(word[0][1]) if word and assignment_target(word) else None
            if target:
                shell.vars[target.group(1)] = None

    def dispatch(self, words: list[Word], docs: list[Heredoc], shell: Shell, depth: int) -> None:
        name = command_name(words[0], shell)
        if name in SHELL_NAMES:
            return self.do_shell(words, docs, shell, depth)
        handler = self.handlers.get(name)
        if handler:
            handler(words, shell, depth)

    def strip_prefix(self, words: list[Word], shell: Shell) -> list[Word]:
        '''Drop leading keywords and `NAME=value` words.
        The assignments are recorded only when no command follows them: before a command
        they last for that command alone, and the command expands its words first.'''
        assigns: list[Word] = []
        for idx, word in enumerate(words):
            if assignment_target(word):
                assigns.append(word)
                continue
            if literal(word, shell) not in KEYWORDS:
                return words[idx:]
        for word in assigns:
            self.assign(word, shell)
        return []

    def assign(self, word: Word, shell: Shell) -> bool:
        target = assignment_target(word)
        if not target:
            return False
        value: Word = [('raw', word[0][1][target.end():]), *word[1:]]
        shell.vars[target.group(1)] = expand(value, shell)
        return True

    def env_split(self, words: list[Word], i: int, shell: Shell) -> tuple[list[Word], int] | None:
        'The words of an `env -S STRING` option at words[i], and how many words the option uses'
        lit = text_of(words[i], shell)
        if lit.startswith('--split-string='):
            text, used = lit.split('=', 1)[1], 1
        elif lit in ('-S', '--split-string') and i + 1 < len(words):
            text, used = text_of(words[i + 1], shell), 2
        elif lit.startswith('-S') and len(lit) > 2:
            text, used = lit[2:], 1
        else:
            return None
        return [token for token in Lexer(text).run() if isinstance(token, list)], used

    def skip_wrapper(self, name: str, words: list[Word], shell: Shell) -> list[Word]:
        'The words after a wrapper command (sudo, env, xargs, ...) and its own options'
        arg_opts, i = WRAPPER_ARG_OPTS[name], 0
        while i < len(words):
            split = self.env_split(words, i, shell) if name == 'env' else None
            if split:
                words, i = [*split[0], *words[i + split[1]:]], 0
                continue
            lit = literal(words[i], shell) or ''
            if name == 'env' and ASSIGN_RE.match(lit):
                shell.vars[lit.split('=', 1)[0]] = None   # the program under env sees a value this guard does not track
                i += 1
                continue
            if not lit.startswith('-'):
                break
            i += 2 if lit in arg_opts else 1
        if name == 'timeout':
            i += 1   # the duration
        return words[i:]

    def operands(self, words: list[Word], shell: Shell) -> Iterator[tuple[str, list[str] | None]]:
        'Non-option arguments as (text as written, expanded values); each value is judged on its own'
        options_done = False
        for word in words:
            values = expand(word, shell)
            if values == ['--'] and not options_done:
                options_done = True
                continue
            if options_done or values is None:
                yield show(word), values
                continue
            kept = [value for value in values if not value.startswith('-')]
            if kept:
                yield show(word), kept

    def check(self, shown: str, values: list[str] | None, shell: Shell, root_ok: bool = False) -> None:
        'root_ok: the path may be a root itself (a `find` start directory, which find does not remove)'
        if values is None:
            self.problems.append(f'{shown}: the path cannot be worked out (unknown variable or command substitution)')
            return
        for value in filter(None, values):
            for path in [value, *glob_matches(value, shell.cwd)]:
                self.check_path(shown, path, shell.cwd, root_ok)

    def check_path(self, shown: str, path: str, cwd: str | None, root_ok: bool) -> None:
        real = resolve(path, cwd)
        if real is None:
            self.problems.append(f'{shown}: relative path, and the working directory is unknown after an earlier cd')
        elif not any(real.startswith(root + os.sep) or root_ok and real == root for root in self.roots):
            self.problems.append(f'{shown} -> {real}')

    def do_rm(self, words: list[Word], shell: Shell, depth: int) -> None:
        if self.fed_depth:
            self.problems.append(
                f'{show(words[0])} run by xargs, parallel or find -exec is banned: the paths are only known at run time. '
                'Use `find ... -delete`, `find ... -exec rm {} +`, or `rm` with literal paths.'
            )
            return
        for shown, values in self.operands(words[1:], shell):
            self.check(shown, values, shell)

    def do_find(self, words: list[Word], shell: Shell, depth: int) -> None:
        args = words[1:]
        lits = [literal(word, shell) or '' for word in args]
        names = [command_name(word, shell) for word in args]
        deletes = '-delete' in lits or any(
            lit in FIND_EXECS and names[idx + 1:idx + 2] and names[idx + 1] in RM_NAMES
            for idx, lit in enumerate(lits)
        )
        for exec_words in self.find_exec_commands(args, lits):
            if command_name(exec_words[0], shell) not in RM_NAMES:
                self.run_fed(exec_words, shell, depth)
        if not deletes:
            return
        skip = find_option_count(lits)
        args, lits = args[skip:], lits[skip:]
        count = next((idx for idx, lit in enumerate(lits) if lit.startswith(('-', '(', '!'))), len(lits))
        if count == 0:
            return self.check('.', ['.'], shell, root_ok=True)
        for word in args[:count]:
            self.check(show(word), expand(word, shell), shell, root_ok=True)

    def find_exec_commands(self, args: list[Word], lits: list[str]) -> Iterator[list[Word]]:
        'The command words of each `-exec ... ;` or `-exec ... +` in find arguments'
        for idx, lit in enumerate(lits):
            if lit not in FIND_EXECS:
                continue
            end = next((j for j in range(idx + 1, len(lits)) if lits[j] in (';', '+')), len(lits))
            if end > idx + 1:
                yield args[idx + 1:end]

    def run_fed(self, words: list[Word], shell: Shell, depth: int) -> None:
        'Scan a command whose arguments are supplied at run time by another program'
        self.fed_depth += 1
        try:
            self.command(words, [], shell.copy(), depth)   # its cd or assignments do not reach the parent
        finally:
            self.fed_depth -= 1

    def do_cd(self, words: list[Word], shell: Shell, depth: int) -> None:
        if self.prefixed or any(literal(word, shell) == '-' for word in words[1:]):
            shell.cwd = None   # `cd -`, or a prefix such as CDPATH=/x or HOME=/x: the result is not tracked
            return
        targets = [values for _, values in self.operands(words[1:], shell)]
        if not targets:
            home = shell.lookup('HOME')
            shell.cwd = home[0] if home else None
            return
        values = targets[0]
        single = values[0] if values is not None and len(values) == 1 else None
        if single is None or shell.cwd is None and not os.path.isabs(single):
            shell.cwd = None
            return
        if self.cdpath_applies(single, shell):
            shell.cwd = None
            return
        shell.cwd = os.path.normpath(os.path.join(shell.cwd or '/', single))

    def cdpath_applies(self, target: str, shell: Shell) -> bool:
        'A relative target that does not start with `.` is searched for in CDPATH, if that is set'
        cdpath_set = 'CDPATH' in shell.vars or bool(os.environ.get('CDPATH'))
        return cdpath_set and not os.path.isabs(target) and not target.startswith('.')

    def forget(self, shell: Shell, names: Iterable[str]) -> None:
        'Mark variables as having an unknown value'
        for name in names:
            shell.vars[name.split('[')[0]] = None

    def do_printf(self, words: list[Word], shell: Shell, depth: int) -> None:
        lits = [literal(word, shell) or '' for word in words[1:]]
        for idx, lit in enumerate(lits):
            if lit == '-v' and idx + 1 < len(lits):
                self.forget(shell, [lits[idx + 1]])
            elif lit.startswith('-v') and len(lit) > 2:
                self.forget(shell, [lit[2:]])

    def do_getopts(self, words: list[Word], shell: Shell, depth: int) -> None:
        operands = list(self.operands(words[1:], shell))
        if len(operands) > 1:
            self.forget(shell, operands[1][1] or [])

    def do_mapfile(self, words: list[Word], shell: Shell, depth: int) -> None:
        operands = list(self.operands(words[1:], shell))
        self.forget(shell, operands[-1][1] or [] if operands else ['MAPFILE'])

    def do_unset(self, words: list[Word], shell: Shell, depth: int) -> None:
        for _, values in self.operands(words[1:], shell):
            self.forget(shell, values or [])

    def do_popd(self, words: list[Word], shell: Shell, depth: int) -> None:
        shell.cwd = None

    def do_for(self, words: list[Word], shell: Shell, depth: int) -> None:
        name = literal(words[1], shell) if len(words) > 1 else None
        if name is None:
            return
        shell.vars[name] = None
        if len(words) < 3 or literal(words[2], shell) != 'in':
            return
        expanded = [expand(word, shell) for word in words[3:]]
        if None not in expanded:
            shell.vars[name] = [value for values in expanded if values for value in values]

    def do_read(self, words: list[Word], shell: Shell, depth: int) -> None:
        for _, values in self.operands(words[1:], shell):
            for name in values or []:
                shell.vars[name] = None

    def do_declare(self, words: list[Word], shell: Shell, depth: int) -> None:
        for word in words[1:]:
            self.assign(word, shell)

    def do_eval(self, words: list[Word], shell: Shell, depth: int) -> None:
        'Scan the eval script; a word that is not a fixed value is scanned as written'
        self.run(' '.join(text_of(word, shell) for word in words[1:]), shell, depth + 1)

    def do_shell(self, words: list[Word], docs: list[Heredoc], shell: Shell, depth: int) -> None:
        'Scan the script given to `bash -c SCRIPT`, or to `bash <<EOF`'
        lits = [literal(word, shell) or '' for word in words[1:]]
        for idx, lit in enumerate(lits[:-1]):
            if SHELL_C_RE.match(lit):
                return self.run(text_of(words[idx + 2], shell), shell.copy(), depth + 1)
        for doc in docs:
            self.run(doc.body, shell.copy(), depth + 1)


class RmSpy(Guard):
    'Records whether a command runs rm, rmdir or unlink, without checking any path'
    saw_rm = False

    def do_rm(self, words: list[Word], shell: Shell, depth: int) -> None:
        self.saw_rm = True


def problems_for(command: str, cwd: str, roots: list[str]) -> list[str]:
    'Every removal in the command that is outside the roots; empty when the command is allowed'
    guard = Guard(roots)
    guard.run(command, Shell(cwd=cwd))
    return guard.problems


def repo_root(start: str) -> str:
    try:
        git = subprocess.run(
            ['git', '-C', start, 'rev-parse', '--show-toplevel'],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return start
    return git.stdout.strip() or start


def runs_rm(command: str, cwd: str) -> bool:
    'True when the command runs rm, rmdir or unlink as a command, at any nesting level'
    spy = RmSpy([cwd])
    try:
        spy.run(command, Shell(cwd=cwd))
    except Exception:   # the lexer failed: report no rm, so the caller gives the parse hint
        return False
    return spy.saw_rm


def log_request(data: dict[str, object], denied: bool) -> None:
    entry = {'time': time.strftime('%Y-%m-%dT%H:%M:%S'), 'denied': denied, **data}
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a') as handle:
        handle.write(json.dumps(entry, default=str) + '\n')


def permission_request(data: dict[str, object]) -> int:
    'Deny a Bash prompt that carries no suggestions; leave every other prompt in place'
    tool_input = data.get('tool_input')
    command = str(tool_input.get('command') or '') if isinstance(tool_input, dict) else ''
    denied = data.get('tool_name') == 'Bash' and not data.get('permission_suggestions')
    log_request(data, denied)
    if not denied:
        return 0
    has_rm = runs_rm(command, str(data.get('cwd') or os.getcwd()))
    decision = {'behavior': 'deny', 'message': RM_GATE_MESSAGE if has_rm else PARSE_GATE_MESSAGE, 'interrupt': False}
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PermissionRequest', 'decision': decision}}))
    return 0


def pre_tool_use(data: dict[str, object]) -> int:
    'Exit code 2, which blocks the call, when the command removes something outside the repo'
    tool_input = data.get('tool_input')
    command = str(tool_input.get('command') or '') if isinstance(tool_input, dict) else ''
    cwd = str(data.get('cwd') or os.getcwd())
    root = repo_root(os.environ.get('CLAUDE_PROJECT_DIR') or cwd)
    try:
        problems = problems_for(command, cwd, [root, *EXTRA_ALLOWED])
    except Exception as err:   # a guard that crashes must not allow the command
        problems = [f'the command could not be parsed ({type(err).__name__}: {err})']
    if not problems:
        return 0
    listed = '\n'.join(f'  - {problem}' for problem in problems)
    print(
        f'BLOCKED: rm is limited to the repo {root}\n{listed}\n'
        f'Allowed: paths below the repo root (nested git repos included) and {", ".join(EXTRA_ALLOWED)}. '
        'Use a literal path inside the repo, or ask the user to run the command themselves.',
        file=sys.stderr,
    )
    return 2


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(data, dict):
        return 0
    if data.get('hook_event_name') != 'PermissionRequest':
        return pre_tool_use(data)
    try:
        return permission_request(data)
    except Exception:   # any failure leaves the normal prompt in place
        return 0


if __name__ == '__main__':
    sys.exit(main())
