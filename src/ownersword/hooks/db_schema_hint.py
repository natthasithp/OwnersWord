#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""db_schema_hint.py - Claude Code PostToolUse / PostToolUseFailure(Bash) hook for psql name guesses.

Failure it prevents: agents guess column and table names (`id`, `created`, a table in another schema),
get `column "x" does not exist`, then spend a round opening the schema - and sometimes guess wrong
again. A blanket "describe before every query" rule would slow down the many queries that are fine.
This hook only acts on the error, and attaches the real names right away:

  * `column "x" does not exist`   -> real columns of the tables named in FROM / JOIN / UPDATE / INTO
  * `relation "x" does not exist` -> close table-name matches in the same database (difflib + stem)

It reconnects with the same target as the failed command: `-h/--host`, `-p/--port`, `-U/--username`,
`-d/--dbname`, plus an optional `docker exec [opts] <container>` prefix. Values it cannot read (shell
variables) are left out so psql falls back to its own defaults (PGHOST, PGUSER ...). When one command holds several
psql calls, the call that contains the wrong name decides.

Safety: catalogue queries are constant SQL read from stdin; the table name travels as a psql variable
(`-v v=<name>` and `:'v'` in the SQL) after it passed a strict identifier check. Nothing from the
command is ever pasted into SQL text, and no shell is involved.

Environment:
  DB_SCHEMA_HINT_TIMEOUT   seconds per psql call (default 6)
  DB_SCHEMA_HINT_CONTAINER, _USER, _DBNAME
                           used when the command's own value is missing or a shell variable (a command with an
                           explicit -h host is never moved into the default container)
  DB_SCHEMA_HINT_CATALOG_USER
                           role that reads the catalogue instead of the command's role; a narrow role does not see
                           every table, and "no such table" would then be wrong
  DB_SCHEMA_HINT_ALL_DBS   "1" = when a table is not in this database, look in the server's other databases too
  DB_SCHEMA_HINT_NOT_FOUND optional sentence added when nothing close exists anywhere
  DB_SCHEMA_HINT_LOG       optional log file path

Fails open: any internal error means exit 0 with no output.
"""
from __future__ import annotations

import datetime
import difflib
import json
import os
import re
import shlex
import subprocess
import sys
from typing import Callable

NAME = re.compile(r"^[A-Za-z_][\w$]{0,62}$")
COL_ERR = re.compile(r'column "?([\w$]+(?:\.[\w$]+)?)"?(?: of relation "([\w$]+)")? does not exist')
REL_ERR = re.compile(r'relation "([\w$.]+)" does not exist')
TABLES_IN_SQL = re.compile(r'\b(?:FROM|JOIN|UPDATE|INTO)\s+(?:ONLY\s+)?("?[\w$]+"?(?:\."?[\w$]+"?)?)', re.I)
NOT_TABLES = {"select", "lateral", "unnest", "generate_series", "json_each", "jsonb_each", "jsonb_array_elements",
              "json_array_elements", "jsonb_to_recordset", "values", "information_schema", "pg_catalog"}
MAX_COLS = 80
MAX_TABLES = 3

COLUMNS_SQL = ("SELECT table_schema || '.' || table_name || '|' || "
               "string_agg(column_name || ' ' || data_type, ', ' ORDER BY ordinal_position) "
               "FROM information_schema.columns WHERE table_name = :'v' "
               "AND table_schema NOT IN ('pg_catalog','information_schema') "
               "GROUP BY table_schema, table_name;\n")
DATABASES_SQL = "SELECT datname FROM pg_database WHERE NOT datistemplate AND datallowconn;\n"
TABLES_SQL = ("SELECT table_schema || '|' || table_name FROM information_schema.tables "
              "WHERE table_schema NOT IN ('pg_catalog','information_schema');\n")

# flag -> key ; long forms accept "--flag=value" or "--flag value"
_FLAGS = {"-h": "host", "--host": "host", "-p": "port", "--port": "port",
          "-U": "user", "--username": "user", "-d": "dbname", "--dbname": "dbname"}
_SAFE_VALUE = re.compile(r"^[\w.:/@+-]{1,255}$")
_DOCKER_OPTS_WITH_VALUE = {"-e", "--env", "-u", "--user", "-w", "--workdir", "--env-file"}

Runner = Callable[[list, str], list]


def _log(msg: str) -> None:
    path = os.environ.get("DB_SCHEMA_HINT_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            ts = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            fh.write("%s %s\n" % (ts, msg))
    except OSError:
        sys.stderr.write("db_schema_hint: log write failed\n")


def _tokens(cmd: str) -> list:
    try:
        return shlex.split(cmd, comments=False, posix=True)
    except ValueError:                          # an open quote, as in one call cut out of `sh -c '...; ...'`
        return [t.strip("'\"") for t in cmd.split()]


_JUST_TEXT = re.compile(r"\s*(?:echo|printf|grep|rg|git|#)(?!\S)")       # "psql" in quotes here is only a word


def _segments(cmd: str) -> list:
    """Pure: [separator before it, text, [where a psql outside quotes starts]] for each part between ; & | and newlines"""
    out, quote, start, i, sep, bare = [], "", 0, 0, "", []
    for m in re.finditer(r"\\.|['\";&|\n]|(?<![\w-])psql(?=\s)", cmd, re.S):
        c, i = m[0], m.start()
        if quote == "'" and c[0] == "\\" and c[1:] == "'":
            quote = ""                          # no escapes between single quotes
        elif quote:
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
        elif c == "psql":
            bare.append(i - start)
        elif c in ";&|\n" and not (c == "&" and (cmd[i - 1:i] == ">" or cmd[i + 1:i + 2] == ">")):
            if c == "|" and i == start and sep == "|":          # "||" is not a pipe
                sep, start = ";", i + 1
                continue
            out.append([sep, cmd[start:i], bare])
            sep, start, bare = c, i + 1, []
    return out + [[sep, cmd[start:], bare]]


def _calls_in(text: str, bare: list, depth: int) -> list:
    """Pure: the psql calls of one part; its quoted words are read only when psql stands nowhere outside quotes"""
    calls = []
    for k, at in enumerate(bare):
        before = text[bare[k - 1] if k else 0:at]
        docker = before.rfind("docker exec ")
        calls.append((before[docker:] if docker >= 0 else "") + text[at:bare[k + 1] if k + 1 < len(bare) else None])
    if bare or depth > 2 or "psql" not in text or _JUST_TEXT.match(text):
        return calls
    toks = _tokens(text)
    for k, t in enumerate(toks):                # `sh -c 'psql ...; psql ...'`: two calls, one container
        if re.search(r"\bpsql\s", t) and len(t) < len(text):
            box = _container(toks[:k])
            calls += [c if not box or c.startswith("docker ") else "docker exec %s %s" % (box, c)
                      for c in _split_calls(re.sub(r"^\w+=", "", t), depth + 1)]
    return calls


def _split_calls(cmd: str, depth: int = 0) -> list:
    """Pure: the psql calls of one command, each with its own `docker exec <container>` prefix and its own SQL. SQL that
    comes in through a pipe or a variable is put behind the call it belongs to."""
    parts = _segments(cmd)
    calls, waiting, given = [], [], {}
    for n, (sep, text, bare) in enumerate(parts):
        here = _calls_in(text, bare, depth)
        if sep != "|":
            waiting = []
        if here:
            here[0] += "".join(" ; " + w for w in waiting)
            calls += here
            waiting = []
            continue
        k = n
        while k + 1 < len(parts) and parts[k + 1][0] == "|" and not parts[k + 1][2]:
            k += 1
        name = re.match(r"\s*(?:export\s+)?(\w+)=", text)
        if name and re.search(r"\$\{?%s\b" % name[1], cmd):
            given[name[1]] = text
        elif k + 1 < len(parts) and parts[k + 1][0] == "|" and (sep != "|" or waiting):
            waiting.append(text)                # `echo '...' | psql`: it feeds the next call
        elif calls:                             # the rest of a here-document or of a pipe belongs to the call before it
            calls[-1] += (sep or ";") + text
    return [c + "".join(" ; " + v for k, v in given.items() if re.search(r"\$\{?%s\b" % k, c)) for c in calls]


def failing_call(cmd: str, text: str) -> str:
    """Pure: of several psql calls, the one the error is about: it holds the SQL line psql printed ("LINE 1: ..."), or
    else the wrong name. The command unchanged when there is one call, or when no call can be told apart."""
    wrong = REL_ERR.search(text) or COL_ERR.search(text)
    calls = _split_calls(cmd) if wrong else []
    if len(calls) < 2:
        return cmd
    name = wrong.group(1).split(".")[-1]        # psql prints an unquoted name in lower case, whatever the SQL said
    rx = re.compile(r"(?<![\w$])%s(?![\w$])" % re.escape(name), re.I if name == name.lower() else 0)
    hit = [c for c in calls if rx.search(c)]
    line = re.search(r"^LINE \d+: (.+)$", text[wrong.end():], re.M)
    shown = " ".join(line.group(1).strip().strip(".").split()) if line else ""
    exact = [c for c in hit if len(shown) >= 8 and shown in " ".join(c.split())]
    return (exact or hit or [cmd])[0]


def parse_target(cmd: str) -> dict:
    """{"container": str|None, "host", "port", "user", "dbname"} of the first psql call, then the configured defaults."""
    out = _parse(cmd)
    if out["container"] and out["host"] in ("localhost", "127.0.0.1", "::1"):
        out["host"] = out["port"] = None        # the container's own server: its socket needs no password
    if not out["host"]:
        out["container"] = out["container"] or os.environ.get("DB_SCHEMA_HINT_CONTAINER") or None
    out["user"] = out["user"] or os.environ.get("DB_SCHEMA_HINT_USER") or None
    out["dbname"] = out["dbname"] or os.environ.get("DB_SCHEMA_HINT_DBNAME") or None
    return out


def _container(toks: list) -> str | None:
    """the container of the first `docker exec [opts] <container>` in these tokens"""
    for k in range(len(toks) - 1):
        if toks[k] == "docker" and toks[k + 1] == "exec":
            j = k + 2
            while j < len(toks) and toks[j].startswith("-"):
                j += 2 if (toks[j] in _DOCKER_OPTS_WITH_VALUE and "=" not in toks[j]) else 1
            if j < len(toks) and toks[j] not in ("sh", "bash") and re.match(r"^[A-Za-z0-9][\w.-]*$", toks[j]):
                return toks[j]
            return None
    return None


def _parse(cmd: str, depth: int = 0) -> dict:
    """Pure: the target written in the command itself."""
    toks = _tokens(cmd)
    if depth < 3 and not any(t == "psql" or t.endswith("/psql") for t in toks):
        # `sh -c '... psql ...'` or VAR="... psql ...": the call sits inside one quoted word
        for k, t in enumerate(toks):
            if re.search(r"\bpsql\s", t) and len(t) < len(cmd):
                inner = _parse(re.sub(r"^\w+=", "", t), depth + 1)
                inner["container"] = inner["container"] or _container(toks[:k])
                return inner
    out = {"container": None, "host": None, "port": None, "user": None, "dbname": None}
    try:
        i = toks.index("psql") if "psql" in toks else next(k for k, t in enumerate(toks) if t.endswith("/psql"))
    except StopIteration:
        return out
    out["container"] = _container(toks[:i])
    j = i + 1
    while j < len(toks):
        t = toks[j]
        if t in (";", "&&", "||", "|") or t.endswith(";"):
            break
        key, val = None, None
        if "=" in t and t.split("=", 1)[0] in _FLAGS and t.startswith("--"):
            key, val = _FLAGS[t.split("=", 1)[0]], t.split("=", 1)[1]
        elif t in _FLAGS:
            key = _FLAGS[t]
            val = toks[j + 1] if j + 1 < len(toks) else None
            j += 1
        elif len(t) > 2 and t[:2] in _FLAGS and not t.startswith("--"):
            key, val = _FLAGS[t[:2]], t[2:]
        if key and val and "$" not in val and _SAFE_VALUE.match(val) and out[key] is None:
            out[key] = val
        j += 1
    return out


def psql_argv(target: dict) -> list:
    """Pure: argv that reaches the same database, reading SQL from stdin."""
    argv = ["docker", "exec", "-i", target["container"]] if target.get("container") else []
    argv.append("psql")
    for flag, key in (("-h", "host"), ("-p", "port"), ("-U", "user"), ("-d", "dbname")):
        if target.get(key):
            argv += [flag, target[key]]
    return argv + ["-AtqX", "-v", "ON_ERROR_STOP=1"]


def run_psql(argv: list, sql: str) -> list:
    timeout = float(os.environ.get("DB_SCHEMA_HINT_TIMEOUT") or 6)
    r = subprocess.run(argv, input=sql, capture_output=True, text=True, timeout=timeout, check=False)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[:200])
    return [ln for ln in r.stdout.splitlines() if ln.strip()]


def tables_in_sql(cmd: str) -> list:
    """Pure: bare table names referenced after FROM / JOIN / UPDATE / INTO, in order, without duplicates."""
    names: list = []
    for raw in TABLES_IN_SQL.findall(cmd):
        t = raw.replace('"', "").split(".")[-1]
        if t.lower() not in NOT_TABLES and t not in names and NAME.match(t):
            names.append(t)
    return names


def close_tables(name: str, rows: list) -> list:
    """Pure: rows of (schema, table) -> display names that look like `name` (exact, shared stem, close spelling)."""
    low = name.lower()
    by_name: dict = {}
    for schema, table in rows:
        by_name.setdefault(table.lower(), []).append((schema, table))
    picked = [k for k in by_name if k == low]
    stem = max(re.split(r"[_$]", low), key=len)
    if len(stem) >= 4:
        picked += sorted(k for k in by_name if stem in k and k not in picked)[:8]
    picked += [k for k in difflib.get_close_matches(low, list(by_name), n=5, cutoff=0.75) if k not in picked]
    out = []
    for k in picked[:12]:
        for schema, table in by_name[k]:
            q = '"%s"' % table if table != table.lower() else table
            out.append(q if schema == "public" else "%s.%s" % (schema, q))
    return out


def _with_var(argv: list, value: str) -> list:
    return argv + ["-v", "v=%s" % value]


def _other_databases(name: str, target: dict, run: Runner) -> list:
    """lines naming close tables in the server's other databases (DB_SCHEMA_HINT_ALL_DBS=1), at most 8"""
    if os.environ.get("DB_SCHEMA_HINT_ALL_DBS") != "1":
        return []
    out = []
    for db in run(psql_argv(target), DATABASES_SQL):
        if db == target.get("dbname") or not _SAFE_VALUE.match(db):
            continue
        try:
            rows = [ln.split("|", 1) for ln in run(psql_argv(dict(target, dbname=db)), TABLES_SQL) if ln.count("|") == 1]
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:  # one unreadable database must not hide the rest
            _log("database skipped %s" % type(e).__name__)
            continue
        near = close_tables(name, [(s, n) for s, n in rows])
        if near:
            out.append((name.lower() not in [n.strip('"').lower() for n in near], "  database %s: %s" % (db, ", ".join(near[:10]))))
    return [ln for _, ln in sorted(out, key=lambda x: x[0])][:8]


def _missing_table(name: str, target: dict, role: str | None, run: Runner) -> list:
    """lines about a table the failed command could not see"""
    where = "in database %s" % target["dbname"] if target.get("dbname") else "in this database"
    rows = [ln.split("|", 1) for ln in run(psql_argv(target), TABLES_SQL) if ln.count("|") == 1]
    here = [s for s, n in rows if n == name]
    if here and role and role != target["user"]:
        return ['table "%s" EXISTS %s (schema %s), but role %s cannot see it (search_path or grants); the name is not '
                "wrong: use a role that can, or write %s.%s" % (name, where, ", ".join(here), role, here[0], name)]
    near = close_tables(name, [(s, n) for s, n in rows])
    others = _other_databases(name, target, run)
    if near:
        return ['no table "%s" visible %s - close matches: %s' % (name, where, ", ".join(near))] + others
    if others:
        return ['no table "%s" %s - other databases on this server:' % (name, where)] + others
    more = os.environ.get("DB_SCHEMA_HINT_NOT_FOUND")
    return ['no table "%s" and nothing close %s - check that you are connected to the right database, and that this '
            "role can see the schema%s" % (name, where, ". " + more if more else "")]


def build_hint(cmd: str, text: str, run: Runner = run_psql) -> str | None:
    """The hint for a failed psql command, or None. `run(argv, sql)` returns output lines (injectable)."""
    if not re.search(r"\bpsql\b", cmd or "") or "does not exist" not in (text or ""):
        return None
    cmd = failing_call(cmd, text)
    target = parse_target(cmd)
    role = target["user"]
    target["user"] = os.environ.get("DB_SCHEMA_HINT_CATALOG_USER") or role
    base = psql_argv(target)
    lines: list = []
    m = REL_ERR.search(text)
    if m:
        t = m.group(1).replace('"', "").split(".")[-1]
        if not NAME.match(t):
            return None
        lines += _missing_table(t, target, role, run)
    else:
        m = COL_ERR.search(text)
        if not m:
            return None
        names = ([m.group(2)] if m.group(2) else []) + tables_in_sql(cmd)
        seen: list = []
        for t in names:
            if t not in seen and NAME.match(t):
                seen.append(t)
        found, missing = [], []
        for t in seen[:MAX_TABLES]:
            rows = run(_with_var(base, t), COLUMNS_SQL)
            for row in rows:
                qual, _, cols = row.partition("|")
                parts = [c for c in cols.split(", ") if c]
                more = " ... (+%d)" % (len(parts) - MAX_COLS) if len(parts) > MAX_COLS else ""
                found.append("  %s: %s%s" % (qual, ", ".join(parts[:MAX_COLS]), more))
            if not rows:
                missing.append(t)
        asked = os.environ.get("DB_SCHEMA_HINT_ALL_DBS") == "1" or os.environ.get("DB_SCHEMA_HINT_NOT_FOUND")
        for t in missing if (found or asked) else []:
            found += ["  " + ln for ln in _missing_table(t, target, role, run)]
        if not found:
            return None
        lines.append('no column "%s" - real columns:' % m.group(1))
        lines += found
    lines.append("Fix the name from this list and rerun once; do not guess other names.")
    return "\n".join(lines)


def _output_text(data: dict) -> str:
    if data.get("hook_event_name") == "PostToolUseFailure":
        return str(data.get("error") or "")
    resp = data.get("tool_response") or {}
    if isinstance(resp, dict):
        return "%s\n%s" % (resp.get("stdout") or "", resp.get("stderr") or "")
    return str(resp)


def main() -> int:
    try:
        data = json.load(sys.stdin)
        cmd = str((data.get("tool_input") or {}).get("command") or "")
        if "psql" not in cmd:
            return 0
        hint = build_hint(cmd, _output_text(data))
        if not hint:
            return 0
        event = data.get("hook_event_name") or "PostToolUse"
        _log("hint %s" % hint.splitlines()[0][:200])
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": hint}}))
    except Exception as e:  # noqa: BLE001 - a broken helper must never block work
        _log("error %s" % type(e).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
