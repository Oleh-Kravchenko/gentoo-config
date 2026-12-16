#!/usr/bin/env python3
"""
prune-package-use.py - find (and optionally remove) dead atoms and bad USE
flags in /etc/portage/package.use (file or directory tree).

  DEAD   atom matches no ebuild in any configured repo (removed / renamed /
         overlay no longer synced)
  BADFLG flag is not in IUSE of ANY version the atom still matches
         (handles `-flag`, and `PYTHON_TARGETS: python3_12` USE_EXPAND lines)
  DUP    exact duplicate atom+flags line within the same file
  NOTINST (report only, never removed) atom matches nothing installed
  INVALID (report only, never removed) line is not a valid atom (stray text,
         shell snippets, typos) - fix by hand

Default is report-only.  --fix rewrites files in place (this repo is in git,
so `git diff` is your undo; add --backup to also write file~, which Portage
ignores).  Lines left with no valid flags are dropped; comments are kept.

Usage:
  prune-package-use.py [--fix] [--backup] [--uninstalled] [--atoms-only] [PATH...]

  PATH           file(s)/dir(s); default /etc/portage/package.use
  --atoms-only   only check for dead atoms, ignore flags (use for
                 package.accept_keywords / package.unmask / package.mask /
                 package.license / package.env, whose tokens aren't USE flags)
  --uninstalled  also report atoms with nothing installed (ROOT/EROOT aware)

Exit status: 0 nothing found, 1 findings reported, 2 error.
Run from a synced tree: `emerge --sync` first, or overlays that aren't
synced will look DEAD.
"""
import os
import shutil
import sys

SKIP_SUFFIX = ("~", ".bak", ".orig", ".rej", ".swp", ".backup", ".euse_backup")


def iter_files(path):
    """Mirror Portage: skip dotfiles, *~, *.bak (plus common leftovers)."""
    if os.path.isdir(path):
        for d, dirs, fs in os.walk(path):
            dirs[:] = sorted(x for x in dirs if not x.startswith("."))
            for f in sorted(fs):
                if f.startswith((".", "#")) or f.endswith(SKIP_SUFFIX):
                    continue
                yield os.path.join(d, f)
    else:
        yield path


class PortageResolver:
    def __init__(self):
        import portage
        from portage.dep import Atom
        from portage.exception import InvalidAtom
        self._Atom, self._Invalid = Atom, InvalidAtom
        eroot = portage.settings["EROOT"]
        self.tree = portage.db[eroot]["porttree"].dbapi
        self.vdb = portage.db[eroot]["vartree"].dbapi
        self._cache = {}

    def atom(self, token):
        try:
            return self._Atom(token, allow_wildcard=True, allow_repo=True)
        except self._Invalid:
            return None

    def candidates(self, token):
        a = self.atom(token)
        return None if a is None else self.tree.xmatch("match-all", a)

    def iuse(self, token):
        key = ("iuse", token)
        if key not in self._cache:
            flags = set()
            for cpv in self.candidates(token) or []:
                flags |= {u.lstrip("+-") for u in
                          self.tree.aux_get(cpv, ["IUSE"])[0].split()}
            self._cache[key] = flags
        return self._cache[key]

    def installed(self, token):
        a = self.atom(token)
        return bool(a is not None and self.vdb.match(a))


def process(path, res, atoms_only, uninstalled, fix):
    """Return (findings, new_lines|None).  findings = [(lineno, kind, text)]."""
    findings, out, seen = [], [], set()
    changed = False
    with open(path, errors="replace") as fh:
        lines = fh.read().splitlines()
    for n, raw in enumerate(lines, 1):
        body, hash_, comment = raw.partition("#")
        tok = body.split()
        if not tok:
            out.append(raw)
            continue
        atom_s, rest = tok[0], tok[1:]
        # shell snippets / junk are not atoms: report, never touch
        if res.atom(atom_s) is None:
            findings.append((n, "INVALID", atom_s + " ..."))
            out.append(raw)
            continue
        # `*/*`, `cat/*`, `*/pkg` style: nothing to verify
        if "*" in atom_s:
            out.append(raw)
            continue
        if not res.candidates(atom_s):
            findings.append((n, "DEAD", atom_s))
            changed = True
            continue
        if uninstalled and not res.installed(atom_s):
            findings.append((n, "NOTINST", atom_s))
        keep, bad, prefix = list(rest), [], ""
        if not atoms_only:
            iuse, keep = res.iuse(atom_s), []
            for t in rest:
                if t.endswith(":"):            # USE_EXPAND group header
                    prefix = t[:-1].lower() + "_"
                    keep.append(t)
                elif t == "-*" or (prefix + t.lstrip("-")) in iuse:
                    keep.append(t)
                else:
                    bad.append(t)
        if bad:
            findings.append((n, "BADFLG", "%s: %s" % (atom_s, " ".join(bad))))
            changed = True
        real = [t for t in keep if not t.endswith(":")]
        sig = (atom_s, tuple(keep))
        if sig in seen and real:
            findings.append((n, "DUP", " ".join([atom_s] + keep)))
            changed = True
            continue
        seen.add(sig)
        if bad and not real and not atoms_only:
            continue                            # nothing valid left: drop line
        if bad:
            line = " ".join([atom_s] + keep)
            out.append(line + ("  #" + comment.strip() if hash_ else ""))
        else:
            out.append(raw)
    return findings, (out if changed else None)


def main(argv):
    fix = "--fix" in argv
    backup = "--backup" in argv
    atoms_only = "--atoms-only" in argv
    uninstalled = "--uninstalled" in argv
    paths = [a for a in argv if not a.startswith("--")] or \
        ["/etc/portage/package.use"]
    try:
        res = PortageResolver()
    except ImportError:
        print("portage module not found - run this on the Gentoo host "
              "(or inside the chroot).", file=sys.stderr)
        return 2
    total = 0
    for root in paths:
        for f in iter_files(root):
            try:
                findings, new = process(f, res, atoms_only, uninstalled, fix)
            except OSError as e:
                print("%s: %s" % (f, e), file=sys.stderr)
                continue
            for n, kind, text in findings:
                print("%s:%d: %-7s %s" % (f, n, kind, text))
            total += len(findings)
            if fix and new is not None:
                if backup:
                    shutil.copy2(f, f + "~")
                with open(f, "w") as fh:
                    fh.write("\n".join(new) + "\n")
    print("\n%d finding(s)%s" % (total, "" if fix else
          "  (report only; re-run with --fix to apply)"), file=sys.stderr)
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
