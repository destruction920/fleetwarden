"""
Read-only SQL checker, driven entirely by an engine profile.

The same code protects every engine; what differs (which statements are
allowed, which words are dangerous, how strings and comments are written)
comes from profile['sql']. It is the FIRST of several guard rails - the
operations also force a read-only session, a timeout and a row cap - and it
is deliberately strict rather than clever: exactly one statement, starting
with an allowed word, containing no denied word.

It is not a sandbox. The query runs under the database's administrative
account, which is why the query page is restricted to administrators.
"""
import re

MAX_SQL_CHARS = 20000
_DB_NAME_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_\-]{0,62}$')


def _scan(sql, lexer):
    """Returns (code, error). `code` is the SQL with comments removed and the
    CONTENT of quoted strings/identifiers blanked, so keyword checks cannot be
    fooled by text inside quotes or comments."""
    out = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ''
        # -- comment (MySQL requires a space or control char after the dashes; being stricter is safe)
        if c == '-' and nxt == '-':
            j = sql.find('\n', i)
            i = n if j == -1 else j
            out.append(' ')
            continue
        if c == '#' and lexer['hash_comments']:
            j = sql.find('\n', i)
            i = n if j == -1 else j
            out.append(' ')
            continue
        if c == '/' and nxt == '*':
            if lexer['executable_comments'] and re.match(r'/\*(!|M!)', sql[i:i + 4]):
                return None, 'Executable comments (/*! ... */) are not allowed.'
            depth, j = 1, i + 2
            while j < n and depth:
                if lexer['nested_block_comments'] and sql.startswith('/*', j):
                    depth += 1
                    j += 2
                elif sql.startswith('*/', j):
                    depth -= 1
                    j += 2
                else:
                    j += 1
            if depth:
                return None, 'Unterminated /* comment.'
            out.append(' ')
            i = j
            continue
        quote_chars = ("'", '"') + (('`',) if lexer['backtick_identifiers'] else ())
        if c in quote_chars:
            j = i + 1
            closed = False
            while j < n:
                if lexer['backslash_escapes'] and sql[j] == '\\' and c != '`':
                    j += 2
                    continue
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:
                        j += 2
                        continue
                    closed = True
                    break
                j += 1
            if not closed:
                return None, 'Unterminated quoted string.'
            out.append(c + c)
            i = j + 1
            continue
        if c == '$' and lexer['dollar_quotes']:
            m = re.match(r'\$[A-Za-z_]?[A-Za-z0-9_]*\$', sql[i:])
            if m:
                tag = m.group(0)
                j = sql.find(tag, i + len(tag))
                if j == -1:
                    return None, 'Unterminated $$ quoted string.'
                out.append("''")
                i = j + len(tag)
                continue
        out.append(c)
        i += 1
    return ''.join(out), None


def validate_sql(sql, profile):
    """Returns (cleaned_sql, error). cleaned_sql has a single trailing semicolon
    removed; error is None when the statement is acceptable."""
    rules = profile['sql']
    sql = (sql or '').strip()
    if not sql:
        return None, 'Enter a SQL query.'
    if len(sql) > MAX_SQL_CHARS:
        return None, f'Query is too long (max {MAX_SQL_CHARS} characters).'
    if '\x00' in sql:
        return None, 'Query contains an invalid character.'
    code, err = _scan(sql, rules['lexer'])
    if err:
        return None, err
    stripped = code.strip()
    while stripped.endswith(';'):
        stripped = stripped[:-1].rstrip()
        sql = sql.rstrip()
        sql = sql[:-1].rstrip() if sql.endswith(';') else sql
    if ';' in stripped:
        return None, 'Only one statement is allowed (found a ";" in the middle).'
    # The mysql client treats `\!`, `\.` and friends as commands ANYWHERE on a line, and psql
    # does the same for `\`. Quoted strings were blanked above, so any backslash left is code.
    if '\\' in stripped:
        return None, 'Client meta-commands (backslash commands) are not allowed.'
    first = re.match(r'\(*\s*([A-Za-z]+)', stripped)
    allowed = [w.lower() for w in rules['allowed_first_words']]
    if not first or first.group(1).lower() not in allowed:
        return None, 'Only read-only statements are allowed: ' + ', '.join(w.upper() for w in rules['allowed_first_words']) + '.'
    for word in rules.get('denied_words') or []:
        if re.search(r'\b' + re.escape(word) + r'\b', stripped, re.IGNORECASE):
            return None, f'"{word}" is not allowed here (it has side effects or reads server files).'
    for pattern in rules.get('denied_patterns') or []:
        m = re.search(pattern, stripped, re.IGNORECASE)
        if m:
            return None, f'"{m.group(0).strip()}" is not allowed here (it has side effects or reads server files).'
    return sql, None


def validate_database(name, default='postgres'):
    name = (name or default).strip()
    if _DB_NAME_RE.match(name):
        return name, None
    return None, 'Database name may contain only letters, digits, "_" and "-".'
