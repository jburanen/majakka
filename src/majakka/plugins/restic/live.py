"""The variables that restic gets on a host, taken from where its backups get them, and the
commands in its crontabs.

A program for awk reads the service, the crontab line, the script or the profile of root that sets
them, and the files that those load. It runs none of them. It works on the host, as root, each time
that restic is needed: Majakka itself only ever learns the names of the variables, not the values.
Only files that belong to root, and that nobody else may change, are read: what is in them decides
what restic does as root.
"""

from __future__ import annotations

import re
import shlex

from pydantic import BaseModel, Field

_SOURCE = re.compile(
    r"unit [A-Za-z0-9][A-Za-z0-9:_.@\\-]{0,200}\.service"
    r"|cron /[^\s\x00-\x1f\x7f]{1,300} [1-9][0-9]{0,2}"
    r"|script /[^\s\x00-\x1f\x7f]{1,300}"
    r"|login"
)
_NAME = re.compile(r"\??[A-Z][A-Z0-9_]{1,80}")
_REPOSITORY = {"RESTIC_REPOSITORY", "RESTIC_REPOSITORY_FILE"}

# Without a single quote, as it is between those in the shell. For mawk, gawk and busybox.
_AWK = r"""
function sq(s,  p, n, i, r) {
  n = split(s, p, /\047/); r = p[1]
  for (i = 2; i <= n; i++) r = r "\047\\\047\047" p[i]
  return "\047" r "\047"
}
function first(c,  l) { l = ""; c | getline l; close(c); return l }
function safe(f,  t) {
  t = " -maxdepth 0 -type f -user 0 ! -perm -020 ! -perm -002 -size -256 2>/dev/null"
  return f ~ /^\// && first("find -L " sq(f) t) != ""
}
function slurp(f,  l, t) {
  if (files++ > 300 || !safe(f)) return ""
  t = ""
  while ((getline l < f) > 0) t = t l "\n"
  close(f)
  return t
}
function put(n, v, b) { val[n] = v; bad[n] = b }
function look(n) {
  X = ""; XB = 0
  if (n in val) { X = val[n]; XB = bad[n] }
  else if (n == "HOME") X = home
  else if (n == "USER" || n == "LOGNAME") X = "root"
  else XB = 1
}
# Only what is as good as a constant. Anything else would have to be run.
function command(s) {
  X = ""; XB = 0
  gsub(/^[ \t]+|[ \t]+$/, "", s)
  if (s == "hostname" || s == "uname -n" || s == "hostname -s") {
    X = first(s " 2>/dev/null"); return
  }
  if (s ~ /^(cat[ \t]+|<[ \t]*)["\047]?\/[^ \t"\047$`|;&<>()*?]+["\047]?$/) {
    sub(/^(cat|<)[ \t]*/, "", s); gsub(/["\047]/, "", s)
    X = slurp(s); sub(/\n+$/, "", X)
    if (X == "") XB = 1
    return
  }
  XB = 1
}
# What starts with a dollar sign or a backquote at i: sets X, and XB if it is not known.
function expand(t, i,  c, j, n, s) {
  X = ""; XB = 0; n = length(t)
  if (substr(t, i, 1) == "`") {
    j = index(substr(t, i + 1), "`")
    if (!j) { XB = 1; return n + 1 }
    command(substr(t, i + 1, j - 1)); return i + j + 1
  }
  c = substr(t, i + 1, 1)
  if (c == "(") {
    s = 0
    for (j = i + 1; j <= n; j++) {
      c = substr(t, j, 1)
      if (c == "(") s++
      else if (c == ")" && --s == 0) break
    }
    command(substr(t, i + 2, j - i - 2)); return j + 1
  }
  if (c == "{") {
    j = index(substr(t, i), "}")
    if (!j) { XB = 1; return n + 1 }
    s = substr(t, i + 2, j - 3)
    if (s ~ /^[A-Za-z_][A-Za-z0-9_]*$/) look(s); else XB = 1
    return i + j
  }
  if (c ~ /[A-Za-z_]/) {
    match(substr(t, i + 1, 200), /^[A-Za-z0-9_]+/); s = substr(t, i + 1, RLENGTH)
    j = i + 1 + RLENGTH; look(s); return j
  }
  if (c ~ /[0-9?#@*$!-]/) { XB = 1; return i + 2 }
  X = "$"; return i + 1
}
function assign(w, b,  j) {
  if (w !~ /^[A-Za-z_][A-Za-z0-9_]*=/) return 0
  j = index(w, "="); put(substr(w, 1, j - 1), substr(w, j + 1), b); return 1
}
function path(w) {
  if (w ~ /^\//) return w
  if (w ~ /^\.\// && cwd != "") return cwd substr(w, 2)
  return ""
}
function option(W, B, j, k,  w, v, b, e, n) {
  w = W[j]; e = index(w, "=")
  if (w ~ /^--/ && e) { v = substr(w, e + 1); b = B[j]; w = substr(w, 1, e - 1) }
  else if (w ~ /^-[rp]./) { v = substr(w, 3); b = B[j]; w = substr(w, 1, 2) }
  else if (j < k) { v = W[j + 1]; b = B[j + 1] }
  else return
  if (w == "-r" || w == "--repo") n = "REPOSITORY"
  else if (w == "-p" || w == "--password-file") n = "PASSWORD_FILE"
  else if (w ~ /^--(repository-file|password-command|cacert|key-hint)$/) {
    n = toupper(substr(w, 3)); gsub(/-/, "_", n)
  } else n = ""
  if (n != "") put("RESTIC_" n, v, b)
}
# For Majakka: the folders and rules of a restic command. Only options from a list, as others may
# have a secret, and a question mark for what is not known without running it.
function tell(W, B, r, k,  N, K, P, n, j, c, w, v, b, e, out, rest, many) {
  n = 0; many = 0
  for (j = 1; j < r; j++) if (W[j] ~ /(^|\/)(docker|podman|ssh|nerdctl|lxc|chroot)$/) many = 1
  for (j = r + 1; j <= k; j++) {
    if (W[j] ~ /^-[^=]*[ \t]/ && !B[j]) {
      e = split(W[j], P, /[ \t]+/)
      for (v = 1; v <= e; v++) if (P[v] != "") { N[++n] = P[v]; K[n] = 0 }
    } else { N[++n] = W[j]; K[n] = B[j] }
  }
  c = out = ""; rest = 0
  for (j = 1; j <= n; j++) {
    w = N[j]; b = K[j]
    if (w ~ /^[0-9]*(>>?|<<?<?)$/) { j++; continue }
    if (w ~ /^[0-9]*[<>]/) continue
    if (!rest && w == "--") { rest = 1; continue }
    if (!rest && w ~ /^-./) {
      e = index(w, "="); v = ""
      if (w ~ /^--/ && e) { v = substr(w, e + 1); w = substr(w, 1, e - 1) }
      else if (valued(c, w)) { v = N[++j]; b = b || K[j] || j > n }
      else if (w ~ /^-[A-Za-z]./) {
        v = substr(w, 3); sub(/^=/, "", v)
        if (valued(c, substr(w, 1, 2))) w = substr(w, 1, 2)
        else if (w ~ /n/) w = "-n"
      }
      if (w == "-n") w = "--dry-run"
      if (w == "-g") w = "--group-by"
      if (c != "forget" && w == "-H" || w == "--hostname") w = "--host"
      if (w ~ /^--(files-from|stdin)/) w = "--other-paths"
      if (w == "--dry-run" && v == "false") continue
      if (w ~ /^--(dry-run|other-paths|retry-lock)$/) out = out "\t" w
      else if (w ~ /^--(host|tag|group-by)$/ || \
               (c == "forget" && w ~ /^(-[lHdwmy]|--keep-[a-z-]+|--path)$/))
        out = out "\t" w "=" (b ? "?" : clean(v))
      continue
    }
    if (c == "") {
      if (b || w !~ /^(backup|forget)$/) return
      c = w; continue
    }
    if (c == "forget") { if (b) out = out "\t?"; continue }
    if (w ~ /^\.\.?(\/|$)/ && cwd != "") w = cwd "/" w
    out = out "\t" (b || many || w !~ /^\// || w ~ /[*?[{]/ ? "?" : clean(w))
  }
  if (c != "") print c out
}
function clean(s) { gsub(/[\t\r\n]/, " ", s); return substr(s, 1, 500) }
# Whether the next word is the value of this option.
function valued(c, w,  all) {
  all = " -r -p -o -g --repo --repository-file --password-file --password-command --key-hint" \
    " --option --cache-dir --cacert --tls-client-cert --limit-upload --limit-download" \
    " --compression --pack-size --retry-lock --http-user-agent --stuck-request-timeout" \
    " --host --hostname --tag --group-by "
  if (c == "forget") {
    if (w ~ /^(-[lHdwmy]|--keep-[a-z-]+)$/) return 1
    all = all "--path --max-unused --max-repack-size "
  } else
    all = all "-e -H --exclude --iexclude --exclude-file --iexclude-file --exclude-if-present" \
      " --exclude-larger-than --files-from --files-from-raw --files-from-verbatim --parent" \
      " --time --stdin-filename --read-concurrency "
  return index(all, " " w " ") > 0
}
# One command: only those that set variables, load a file, or make the backup matter.
function statement(W, B, k, d,  i, j, r, m, c, t) {
  i = 1
  while (i <= k && W[i] ~ /^(then|do|else|if|elif|while|until|time|!|\{)$/) i++
  if (i > k) return
  r = m = 0
  for (j = i; j <= k; j++) {
    if (!r && W[j] ~ /(^|\/)restic$/) r = j
    else if (r && W[j] == "backup") m = 1
  }
  if (r && plan) { if (W[i] !~ /^(echo|printf|logger)$/) tell(W, B, r, k); return }
  if (r) {
    if (!m) return
    for (j = i; j < r; j++) assign(W[j], B[j])
    for (j = r + 1; j <= k; j++) option(W, B, j, k)
    done = 1; return
  }
  for (j = i; j <= k && W[j] ~ /^[A-Za-z_][A-Za-z0-9_]*=/; j++);
  c = j > k ? "" : W[j]
  if (c == "" || c ~ /^(export|declare|typeset|readonly|local)$/) {
    for (j = i; j <= k; j++) assign(W[j], B[j])
    return
  }
  if (c == "cd") { cwd = W[j + 1] ~ /^\// ? W[j + 1] : ""; sub(/\/+$/, "", cwd); return }
  if (d > 4) return
  if (c == "." || c == "source") { shell(slurp(path(W[j + 1])), d + 1); return }
  for (r = j; r <= k && !done; r++) {
    if (r > j && W[r - 1] == "-c" && W[r] ~ /restic/) { shell(W[r], d + 1); continue }
    if (path(W[r]) == "") continue
    t = slurp(path(W[r]))
    if (t !~ /restic|RESTIC/) continue
    if (t !~ /^#![^\n]*sh/ && !(r > j && W[r - 1] ~ /(^|\/)(ba|da|z|k)?sh$/)) continue
    for (m = i; m < j; m++) assign(W[m], B[m])
    shell(t, d + 1)
  }
}
# The words of a script, up to the first backup in it. plain: only a list of variables.
function shell(t, d, plain,  i, n, c, x, j, w, h, b, k, W, B) {
  n = length(t); i = 1; k = h = b = 0; w = ""
  while (i <= n && !done) {
    c = substr(t, i, 1)
    if (c == "\\") {
      x = substr(t, i + 1, 1)
      if (x != "\n") { w = w x; h = 1 }
      i += 2
    } else if (c == "\047") {
      j = index(substr(t, i + 1), "\047")
      if (!j) return
      w = w substr(t, i + 1, j - 1); h = 1; i += j + 1
    } else if (c == "\"") {
      h = 1; i++
      while (i <= n && (c = substr(t, i, 1)) != "\"") {
        if (c == "\\") {
          x = substr(t, i + 1, 1)
          if (x != "\n") w = w (index("\"\\$`", x) ? "" : c) x
          i += 2
        } else if (!plain && (c == "$" || c == "`")) { i = expand(t, i); w = w X; if (XB) b = 1 }
        else { w = w c; i++ }
      }
      i++
    } else if (!plain && (c == "$" || c == "`")) { i = expand(t, i); w = w X; h = 1; if (XB) b = 1 }
    else if (!plain && c == "#" && !h) {
      j = index(substr(t, i), "\n")
      if (!j) break
      i += j - 1
    } else if (c == " " || c == "\t" || c == "\n" || (!plain && index(";&|()", c))) {
      if (h) { W[++k] = w; B[k] = b; w = ""; h = b = 0 }
      if (c != " " && c != "\t") { statement(W, B, k, d); k = 0 }
      i++
    } else if (!plain && c == "~" && (!h || w ~ /^[A-Za-z_][A-Za-z0-9_]*=$/) && \
               substr(t, i + 1, 1) ~ /^[\/ \t\n]?$/) {
      w = w home; h = 1; i++
    } else { w = w c; h = 1; i++ }
  }
  if (done) return
  if (h) { W[++k] = w; B[k] = b }
  statement(W, B, k, d)
}
# A line of a crontab, or of a file for systemd or PAM: the value goes on to its end.
function line(l,  j, n, v, q) {
  if (l !~ /^[ \t]*(export[ \t]+)?[A-Za-z_][A-Za-z0-9_]*[ \t]*=/) return 0
  j = index(l, "="); n = substr(l, 1, j - 1); v = substr(l, j + 1)
  sub(/^[ \t]*(export[ \t]+)?/, "", n); sub(/[ \t]+$/, "", n)
  gsub(/^[ \t]+|[ \t\r]+$/, "", v); q = substr(v, 1, 1)
  if ((q == "\"" || q == "\047") && length(v) > 1 && substr(v, length(v)) == q)
    v = substr(v, 2, length(v) - 2)
  put(n, v, 0); return 1
}
function lines(t,  L, n, i) { n = split(t, L, /\n/); for (i = 1; i <= n; i++) line(L[i]) }
function unit(u,  c, l, t, E, n, i) {
  c = "systemctl show -p Environment --value -- " sq(u) " 2>/dev/null"
  while ((c | getline l) > 0) shell(l, 9, 1)
  close(c)
  c = "systemctl show -p EnvironmentFiles --value -- " sq(u) " 2>/dev/null"; n = 0
  while ((c | getline l) > 0) if (sub(/ \(ignore_errors=(yes|no)\)$/, "", l)) E[++n] = l
  close(c)
  for (i = 1; i <= n; i++) lines(slurp(E[i]))
  c = "systemctl cat -- " sq(u) " 2>/dev/null"; n = 0; t = ""
  while ((c | getline l) > 0) {
    if (l ~ /\\$/) { t = t substr(l, 1, length(l) - 1) " "; continue }
    l = t l; t = ""
    if (l !~ (plan ? "^ExecStart(Pre|Post)?[ \t]*=" : "^ExecStart[ \t]*=")) continue
    sub(/^ExecStart(Pre|Post)?[ \t]*=[ \t]*[-@:+!|]*/, "", l)
    if (l == "") n = 0; else E[++n] = l
  }
  close(c)
  for (i = 1; i <= n && !done; i++) shell(E[i], 0)
}
# The command of a crontab line. Those outside of the spool have the user before it.
function after(f, l,  m, k) {
  m = (l ~ /^@/ ? 1 : 5) + (f ~ /\/spool\/cron\// ? 0 : 1)
  for (k = 0; k < m; k++) sub(/^[^ \t]+[ \t]+/, "", l)
  return l
}
# How long the word is that a command starts with, with its quotes.
function span(s,  n, i, c, q, p) {
  n = length(s); q = ""; p = 0
  for (i = 1; i <= n; i++) {
    c = substr(s, i, 1)
    if (q != "\047" && c == "\\") i++
    else if (q != "") { if (c == q) q = "" }
    else if (c == "\"" || c == "\047" || c == "`") q = c
    else if (c == "(" && (p || substr(s, i - 1, 1) == "$")) p++
    else if (c == ")" && p) p--
    else if (!p && index(" \t;&|()<>", c)) break
  }
  return i - 1 > n ? n : i - 1
}
# A command without the secrets in it. Rather too much is left out than too little.
function mask(s,  out, n, w, u, c, q, start, said, hide, name, old, last) {
  out = last = ""; start = 1; said = hide = 0
  while (s != "") {
    n = span(s)
    if (!n) {
      if (substr(s, 1, 3) == "<<<") { out = out "<<<"; s = substr(s, 4); hide = 1; continue }
      c = substr(s, 1, 1); out = out c; s = substr(s, 2)
      if (index(";&|()", c)) { start = 1; said = hide = 0 }
      continue
    }
    w = substr(s, 1, n); s = substr(s, n + 1); u = w; gsub(/["\047\\]/, "", u); q = substr(w, 1, 1)
    if (hide == 1 || said || (hide == 2 && u ~ /:/)) { out = out "***"; hide = 0; continue }
    hide = 0; old = last; last = u
    if (old == "-c" && u ~ /[ \t]/) {
      # A command of its own.
    } else if (u ~ /^[A-Za-z_][A-Za-z0-9_]*=/) {
      name = substr(u, 1, index(u, "=") - 1)
      if (name !~ /(_FILE|_DIR|_REPOSITORY)$/ && name !~ /^(PATH|HOME|SHELL|LANG|LC_ALL|TZ)$/) {
        out = out name "=***"; continue
      }
    } else if (start) {
      start = 0
      if (u ~ /(^|\/)(echo|printf)$/) said = 1
    }
    if (u ~ /^-p./) { out = out "-p***"; continue }
    if (u ~ /^-/ && tolower(u) ~ /^--?[a-z0-9-]*(pass|secret|token|key|auth|header|user|cred)/ && \
        u !~ /^-[^=]*-(file|hint)(=|$)/) {
      n = index(u, "=")
      if (n) { out = out substr(u, 1, n) "***"; continue }
      hide = 1
    } else if (u == "-H") hide = 1
    else if (u == "-u") hide = 2
    if ((q == "\"" || q == "\047") && substr(w, length(w)) == q && u ~ /[ \t]/)
      w = q mask(substr(w, 2, length(w) - 2)) q
    else if (w ~ /[$`].*[ \t]/ && tolower(w) ~ /echo|printf|pass|secret|token|key/) w = "***"
    gsub(/:\/\/[^ \t]*@/, "://***@", w)
    if (w ~ /:\/\//) sub(/\?.*/, "?***", w)
    out = out w
  }
  return out
}
# Whether a crontab line is for restic: sets WHEN, and ROOT if it is root who runs it.
function entry(f, l,  F, n, u) {
  n = split(l, F, /[ \t]+/)
  if (l !~ /restic/) return 0
  if (F[1] ~ /^@[a-z]+$/) { WHEN = F[1]; u = F[2] }
  else if (F[1] ~ /^[0-9*]/ && n > 5) {
    WHEN = F[1] " " F[2] " " F[3] " " F[4] " " F[5]; u = F[6]
  } else return 0
  ROOT = f ~ /\/spool\/cron\// || u == "root"
  return 1
}
function shown(l) { l = mask(l); gsub(/[\t\r]/, " ", l); return l }
# For Majakka: the file, when, 1 if it makes a backup, its number among these lines, 1 if Majakka
# can run it, and the command. Also of other users.
function crontab(f,  l, b, c, own) {
  own = safe(f); c = 0
  while ((getline l < f) > 0) {
    sub(/^[ \t]+/, "", l)
    if (!entry(f, l)) continue
    b = l ~ /backup/ || l !~ /forget|prune|check|unlock/
    print f "\t" WHEN "\t" b "\t" (++c) "\t" (own && ROOT) "\t" shown(after(f, l))
  }
}
# For the shell: a line as cron would run it, with the variables above it. Nothing if it is not
# the one that Majakka showed any more. After the first % is what the command reads.
function one(f, want, expect,  L, n, i, j, l, c, k, x, out) {
  n = split(slurp(f), L, /\n/); c = 0
  for (i = 1; i <= n; i++) {
    l = L[i]; sub(/^[ \t]+/, "", l)
    if (l ~ /^#/ || (l !~ /^[0-9*@]/ && line(l))) continue
    if (!entry(f, l) || ++c != want) continue
    l = after(f, l)
    if (!ROOT || shown(l) != expect) return
    out[1] = out[2] = ""; k = 1
    for (j = 1; j <= length(l); j++) {
      x = substr(l, j, 1)
      if (x == "\\" && substr(l, j + 1, 1) == "%") { x = "%"; j++ }
      else if (x == "%") { if (k == 1) { k = 2; continue } x = "\n" }
      out[k] = out[k] x
    }
    for (x in val) print "export " x "=" sq(val[x])
    print "_line=" sq(out[1]) "; _input=" sq(out[2])
    return
  }
}
# For the shell: the whole crontab "from", which is a copy of f, with another schedule and command
# in one line, or without that line. An empty command stays as it is. Returns 0 if it was done.
function edit(from, f, want, expect, when, cmd, remove,  L, n, i, l, c, u, was, ok) {
  n = split(slurp(from), L, /\n/); c = ok = 0
  for (i = 1; i < n; i++) {
    l = L[i]; sub(/^[ \t]+/, "", l)
    if (l !~ /^#/ && !(l !~ /^[0-9*@]/ && line(l)) && entry(f, l) && ++c == want) {
      was = after(f, l)
      if (!ROOT || shown(was) != expect) return 1
      ok = 1
      if (remove) continue
      u = f ~ /\/spool\/cron\// ? "" : "root "
      print when " " u (cmd == "" ? was : cmd)
      continue
    }
    print L[i]
  }
  return ok ? 0 : 1
}
# Each line for restic is a source of its own: "want" is its number, or 0 to show all.
function cron(f, want,  L, n, i, l, c, k, m, V, G) {
  n = split(slurp(f), L, /\n/); c = 0
  for (i = 1; i <= n; i++) {
    l = L[i]; sub(/^[ \t]+/, "", l)
    if (l ~ /^#/ || (l !~ /^[0-9*@]/ && line(l))) continue
    if (l !~ /restic/ || (l !~ /backup/ && l ~ /forget|prune|check|unlock/)) continue
    l = after(f, l)
    if (++c != want && want) continue
    gsub(/\\%/, "%", l)
    split("", V); split("", G)
    for (k in val) { V[k] = val[k]; G[k] = bad[k] }
    cwd = home; done = 0; shell(l, 0)
    if (want) return
    print "@@env cron " f " " c; show()
    split("", val); split("", bad)
    for (k in V) { val[k] = V[k]; bad[k] = G[k] }
  }
}
# The restic commands of each of the lines that crontab() shows, by the same number.
function plans(f,  L, n, i, l, c, k, V, G) {
  n = split(slurp(f), L, /\n/); c = 0
  for (i = 1; i <= n; i++) {
    l = L[i]; sub(/^[ \t]+/, "", l)
    if (l ~ /^#/ || (l !~ /^[0-9*@]/ && line(l))) continue
    if (!entry(f, l)) continue
    print "@@plan cron " f " " (++c)
    l = after(f, l); gsub(/\\%/, "%", l)
    split("", V); split("", G)
    for (k in val) { V[k] = val[k]; G[k] = bad[k] }
    cwd = home; shell(l, 0)
    split("", val); split("", bad)
    for (k in V) { val[k] = V[k]; bad[k] = G[k] }
  }
}
function show(  n, t) {
  for (n in val) {
    if (n !~ /^(RESTIC|AWS|B2|AZURE|GOOGLE|OS|ST|RCLONE)_[A-Z0-9_]+$/) continue
    if (names) {
      print (bad[n] ? "?" : "") n
      # Where the backups go, without a login in it.
      if (n == "RESTIC_REPOSITORY" && !bad[n]) {
        t = val[n]; sub(/:\/\/[^\/]*@/, "://", t); gsub(/[\t\r\n]/, " ", t); print "=" t
      }
    }
    else if (!bad[n]) print "export " n "=" sq(val[n])
  }
}
BEGIN {
  if (ARGV[3] == "crontab") { crontab(ARGV[4]); exit }
  names = ARGV[1] == "names"; plan = ARGV[1] == "plan"; home = ARGV[2]; kind = ARGV[3]; cwd = home
  if (plan) {
    if (kind == "cron") { plans(ARGV[4]); exit }
    print "@@plan " kind " " ARGV[4]
    if (kind == "unit") unit(ARGV[4]); else shell(slurp(ARGV[4]), 0)
    exit
  }
  if (kind == "edit")
    exit edit(ARGV[4], ARGV[5], ARGV[6] + 0, ARGV[7], ARGV[8], ARGV[9], ARGV[10] == "remove")
  if (kind == "line") { one(ARGV[4], ARGV[5] + 0, ARGV[6]); exit }
  if (kind == "cron") { cron(ARGV[4], ARGV[5] + 0); if (!names) show(); exit }
  if (kind == "unit") unit(ARGV[4])
  else if (kind == "script") shell(slurp(ARGV[4]), 0)
  else for (i = 4; i < ARGC; i++) {
    if (ARGV[i] ~ /\/environment$/) lines(slurp(ARGV[i]))
    else { t = slurp(ARGV[i]); done = 0; if (t ~ /restic|RESTIC/) shell(t, 0) }
  }
  if (names) print "@@env " kind (kind == "login" ? "" : " " ARGV[4])
  show(); exit
}
"""

# live names|values <source>: the names to show to Majakka, or lines for the shell with the values.
# live names crontab <file>: the lines for restic in it. live values line <file> <number> <command
# as shown>: for the shell, to run one. live plan cron|unit|script <which>: what its restic commands
# back up and keep, see tell() and retention.py.
DEFINE = (
    "HOME=~root; export HOME; live() { m=$1; shift; "
    '[ "$1" != login ] || set -- login /etc/environment /etc/profile /etc/profile.d/*.sh '
    '"$HOME/.profile" "$HOME/.bash_profile" "$HOME/.bash_login" "$HOME/.bashrc" '
    '"$HOME/.zshenv" "$HOME/.zshrc"; '
    f'awk \'{_AWK}\' "$m" "$HOME" "$@" 2>/dev/null; }}; '
)


class Source(BaseModel):
    """Something on the host that sets variables for restic."""

    id: str  # "unit <service>", "cron <file> <number of the line>", "script <file>" or "login"
    names: list[str] = Field(default_factory=list)
    unknown: list[str] = Field(default_factory=list)  # only running it would tell their values
    repository: str = ""  # its address, without a login

    @property
    def usable(self) -> bool:
        return bool(_REPOSITORY & set(self.names))

    @property
    def label(self) -> str:
        return label(self.id)


# Run restic in a login shell, as someone who types it there would. Not a choice of the user:
# they are tried if nothing else on the host tells how to reach the repository.
ACCOUNT, ROOT = "shell account", "shell root"
SHELLS = {ACCOUNT: "The shell of the account that Majakka uses", ROOT: "The shell of root"}


def label(source: str) -> str:
    if source in SHELLS:
        return SHELLS[source]
    kind, _, rest = source.partition(" ")
    if kind == "cron":
        file, _, number = rest.rpartition(" ")
        return f"{file}, restic line {number}"
    return rest or "The login profile of root"


def is_source(text: str) -> bool:
    return _SOURCE.fullmatch(text) is not None


def source(id_: str, lines: list[str]) -> Source | None:
    """From what ``live names`` printed."""
    if not is_source(id_):
        return None
    found = sorted({x for x in lines if _NAME.fullmatch(x)})
    return Source(
        id=id_,
        names=[x for x in found if x[0] != "?"],
        unknown=[x[1:] for x in found if x[0] == "?"],
        repository=next((x[1:500] for x in lines if x[0] == "="), ""),
    )


def load(source: str) -> str:
    """Shell commands that set the variables. The values stay in that shell: they are not in the
    arguments of a program, where other users of the host could see them."""
    if not is_source(source):
        raise ValueError("not a source of variables")
    return f'{DEFINE}v=$(live values {shlex.join(source.split(" "))}); eval "$v"; unset v; '
