"""
Skyrim Mod Checker
Reads a Vortex-managed Skyrim SE/AE install and reports mods that are
duplicated, overwritten, disabled, broken for your game version, or missing
their masters. It only READS files - it never changes anything.

Usage:  ModChecker.exe                     (auto-detects paths)
        ModChecker.exe --data "S:\\...\\Skyrim Special Edition\\Data"
        ModChecker.exe --runtime 1.6.1170  (override detected game version)
"""

import argparse
import collections
import datetime
import json
import os
import re
import struct
import sys

VERSION = "0.3.0"

BASE_MASTERS = ["skyrim.esm", "update.esm", "dawnguard.esm",
                "hearthfires.esm", "dragonborn.esm"]
IGNORED_STAGING_FILES = {"__folder_managed_by_vortex", "meta.ini"}
PLUGIN_EXTS = (".esp", ".esm", ".esl")
KNOWN_OUTPUT = [(re.compile(rx), label) for rx, label in [
    (r"^shadercache/", "Shader cache (Community Shaders)"),
    (r"^sseedit cache/", "SSEEdit cache"),
    (r"^sseedit backups/|^[^/]+\.(esm|esp|esl)\.save\.", "SSEEdit backups of plugins it edited"),
    (r"^dialogueviews/", "Creation Kit dialogue views"),
    (r"^source/scripts/|^scripts/source/|^scripts\.zip$", "Script source files (Creation Kit)"),
    (r"^unifiedwatercache/|^uwloadorder\.hash$", "Water cache"),
    (r"^[^/]+\.log$|^calientetools/bodyslide/log_bs\.txt$", "Log files"),
    (r".*\.vortex_backup$", "Vortex backups of files that were in Data before a mod replaced them"),
    (r"(^|.*/)(thumbs\.db|desktop\.ini)$", "Windows folder thumbnails"),
    (r"^meshes/(actors/.*/(behaviors?|characters?|character assets)/[^/]+\.hkx|"
     r"animationdatasinglefile\.txt|animationsetdatasinglefile\.txt|.*/_1stperson/.*\.hkx)$",
     "Animation tool output (Pandora / Nemesis / FNIS)"),
    (r"^tools/generatefnis_for_users/", "FNIS working files"),
    (r"^pandora_engine/(activemods\.json|previousoutput\.txt)$", "Pandora working files"),
    (r"^mcm/settings/|^skse/plugins/chargen/(exported|presets)/|"
     r"^calientetools/bodyslide/(bodyslide|buildselection)\.xml$|"
     r"^seasons/(mainformswap_win|serialization)\.ini$|"
     r"^skse/plugins/communityshaders/appliedoverrides\.json$",
     "Your own settings, presets and saved choices"),
]]
# names Nexus uploaders often leave as-is; matching these means nothing
GENERIC_NAMES = {"main", "main file", "main files", "optional", "optional file", "optional files",
                 "update", "patch", "patches", "fix", "hotfix", "esp", "esl", "plugin", "core"}
# words that mean "this is a companion to X", not "this is another copy of X"
ADDON_WORDS = {"patch", "patches", "addon", "addons", "add", "fix", "fixes", "compatibility",
               "compat", "plugin", "plugins", "installer", "fomod", "update", "hotfix",
               "esl", "esp", "espfe", "translation"}


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def norm(path):
    """Case-insensitive, slash-agnostic key for comparing Windows paths."""
    return path.replace("\\", "/").strip("/").lower()


def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024


def parse_vortex_name(folder):
    """Split a Vortex staging folder name into (display name, nexus id).

    Vortex names folders like 'Mod Name-12345-1-2-3-1700000000'
    (name - mod id - version parts - upload timestamp). Returns (folder, None)
    if it doesn't fit the pattern (manually added mods, etc).
    """
    folder = re.sub(r"\.\d+$", "", folder)          # Vortex adds .1, .2 to repeat installs
    # newer Vortex: 'Mod Name 12345 1.2.3 2026-07-12T04-04Z abcdefghi'
    m = re.match(r"^(.*?)\s+(\d{2,})\s+\S+\s+\d{4}-\d{2}-\d{2}T\d{2}-\d{2}Z\s+\w+$", folder)
    if m:
        return m.group(1).strip(), m.group(2)
    parts = folder.split("-")
    if len(parts) < 3 or not (parts[-1].isdigit() and len(parts[-1]) >= 9):
        return folder, None
    body = parts[:-1]
    for i, seg in enumerate(body):
        s = seg.strip()
        if (i > 0 and s.isdigit() and len(s) >= 2
                and len(body) - i <= 6
                and all(len(x) <= 6 for x in body[i + 1:])):
            return "-".join(body[:i]).strip(), s
    return folder, None


def simplify_name(name):
    """Lowercase name with versions, sizes and punctuation stripped."""
    n = name.lower()
    n = re.sub(r"\bv?\d+(\.\d+)+\w*", " ", n)          # versions like v1.2.3
    n = re.sub(r"\b\d+k\b", " ", n)                    # 2k / 4k
    n = re.sub(r"[^a-z0-9]+", " ", n)
    return " ".join(n.split())


# --------------------------------------------------------------------------
# path detection
# --------------------------------------------------------------------------

def detect_data_folder():
    if os.name == "nt":
        try:
            import winreg
            for root in (winreg.HKEY_LOCAL_MACHINE,):
                for key in (r"SOFTWARE\WOW6432Node\Bethesda Softworks\Skyrim Special Edition",
                            r"SOFTWARE\Bethesda Softworks\Skyrim Special Edition"):
                    try:
                        with winreg.OpenKey(root, key) as k:
                            path, _ = winreg.QueryValueEx(k, "installed path")
                            data = os.path.join(path, "Data")
                            if os.path.isdir(data):
                                return data
                    except OSError:
                        pass
        except ImportError:
            pass
    return None


def detect_runtime(game_dir):
    """Work out the game version from the skse64_1_x_x.dll in the game folder."""
    found = []
    try:
        for f in os.listdir(game_dir):
            m = re.fullmatch(r"skse64_(\d+)_(\d+)_(\d+)\.dll", f, re.I)
            if m:
                found.append(tuple(int(x) for x in m.groups()))
    except OSError:
        pass
    return sorted(found)[-1] if found else None


def plugins_txt_path():
    local = os.environ.get("LOCALAPPDATA")
    if local:
        p = os.path.join(local, "Skyrim Special Edition", "plugins.txt")
        if os.path.isfile(p):
            return p
    return None


# --------------------------------------------------------------------------
# readers
# --------------------------------------------------------------------------

def load_deployments(data_dir, game_dir):
    """Read every vortex.deployment*.json (Data folder and game root)."""
    deployments = []
    for folder in (data_dir, game_dir):
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for f in names:
            if f.lower().startswith("vortex.deployment") and f.lower().endswith(".json"):
                path = os.path.join(folder, f)
                try:
                    with open(path, encoding="utf-8") as fh:
                        d = json.load(fh)
                    d["_file"] = path
                    d["_folder"] = folder
                    deployments.append(d)
                except (OSError, ValueError) as e:
                    print(f"  ! could not read {path}: {e}")
    return deployments


def scan_staging(staging):
    """Return {mod folder: {"files": set(normalized relpaths), "size": bytes}}."""
    mods = {}
    for entry in sorted(os.listdir(staging)):
        root = os.path.join(staging, entry)
        if not os.path.isdir(root):
            continue
        files, size = set(), 0
        for dirpath, _, filenames in os.walk(root):
            for f in filenames:
                if f.lower() in IGNORED_STAGING_FILES:
                    continue
                full = os.path.join(dirpath, f)
                rel = os.path.relpath(full, root)
                if norm(rel).startswith("fomod/"):
                    continue
                files.add(norm(rel))
                try:
                    size += os.path.getsize(full)
                except OSError:
                    pass
        mods[entry] = {"files": files, "size": size}
    return mods


def read_plugin_masters(path):
    """Return the list of master files a .esp/.esm/.esl depends on."""
    masters = []
    with open(path, "rb") as fh:
        head = fh.read(24)
        if len(head) < 24 or head[:4] != b"TES4":
            raise ValueError("not a Skyrim plugin")
        size = struct.unpack_from("<I", head, 4)[0]
        data = fh.read(size)
    pos = 0
    while pos + 6 <= len(data):
        sig = data[pos:pos + 4]
        ln = struct.unpack_from("<H", data, pos + 4)[0]
        val = data[pos + 6:pos + 6 + ln]
        if sig == b"MAST":
            masters.append(val.split(b"\0", 1)[0].decode("cp1252", "replace"))
        pos += 6 + ln
    return masters


def pack_version(major, minor, build, sub=0):
    return (major << 24) | (minor << 16) | ((build & 0xFFF) << 4) | (sub & 0xF)


def unpack_version(v):
    return f"{v >> 24}.{(v >> 16) & 0xFF}.{(v >> 4) & 0xFFF}"


def read_skse_dll(path):
    """Look inside an SKSE plugin .dll for its version-compatibility block.

    Returns a dict:
      kind: "ae" (has SKSEPlugin_Version), "se-only" (only SKSEPlugin_Query),
            or "not-skse" (helper dll)
      plus name / compatible / flags for "ae" plugins.
    """
    with open(path, "rb") as fh:
        blob = fh.read()
    if blob[:2] != b"MZ":
        raise ValueError("not a dll")
    pe = struct.unpack_from("<I", blob, 0x3C)[0]
    if blob[pe:pe + 4] != b"PE\0\0":
        raise ValueError("not a PE file")
    coff = pe + 4
    nsections = struct.unpack_from("<H", blob, coff + 2)[0]
    opt_size = struct.unpack_from("<H", blob, coff + 16)[0]
    opt = coff + 20
    magic = struct.unpack_from("<H", blob, opt)[0]
    dd = opt + (112 if magic == 0x20B else 96)
    exp_rva, exp_size = struct.unpack_from("<II", blob, dd)
    sections = []
    sec = opt + opt_size
    for i in range(nsections):
        vsize, va, rawsize, rawptr = struct.unpack_from("<IIII", blob, sec + i * 40 + 8)
        sections.append((va, max(vsize, rawsize), rawptr))

    def rva2off(rva):
        for va, size, raw in sections:
            if va <= rva < va + size:
                return raw + rva - va
        raise ValueError("bad rva")

    exports = {}
    if exp_rva:
        e = rva2off(exp_rva)
        n_names = struct.unpack_from("<I", blob, e + 24)[0]
        funcs, names, ords = struct.unpack_from("<III", blob, e + 28)
        for i in range(n_names):
            name_rva = struct.unpack_from("<I", blob, rva2off(names) + i * 4)[0]
            no = rva2off(name_rva)
            name = blob[no:blob.index(b"\0", no)].decode("ascii", "replace")
            ordinal = struct.unpack_from("<H", blob, rva2off(ords) + i * 2)[0]
            exports[name] = struct.unpack_from("<I", blob, rva2off(funcs) + ordinal * 4)[0]

    if "SKSEPlugin_Version" in exports:
        o = rva2off(exports["SKSEPlugin_Version"])
        name = blob[o + 8:o + 264].split(b"\0", 1)[0].decode("utf-8", "replace")
        indep = struct.unpack_from("<I", blob, o + 776)[0]
        compat = [v for v in struct.unpack_from("<16I", blob, o + 780) if v]
        return {"kind": "ae", "name": name, "flags": indep, "compatible": compat}
    if "SKSEPlugin_Query" in exports:
        return {"kind": "se-only"}
    return {"kind": "not-skse"}


# --------------------------------------------------------------------------
# the checks
# --------------------------------------------------------------------------

class Report:
    def __init__(self):
        self.sections = []

    def add(self, title, explain, lines, level):
        self.sections.append((level, title, explain, lines))

    def text(self, header):
        order = {"PROBLEM": 0, "REVIEW": 1, "INFO": 2}
        out = [header, ""]
        counts = collections.Counter(s[0] for s in self.sections if s[3])
        out.append("SUMMARY: "
                   + ", ".join(f"{counts.get(k, 0)} {k.lower()} section(s)"
                               for k in ("PROBLEM", "REVIEW", "INFO")))
        out.append("  PROBLEM = likely causing crashes or bugs")
        out.append("  REVIEW  = probably redundant, worth a look")
        out.append("  INFO    = harmless, for your information")
        out.append("")
        for level, title, explain, lines in sorted(self.sections, key=lambda s: order[s[0]]):
            out.append("=" * 78)
            out.append(f"[{level}] {title}" + ("" if lines else "  -  nothing found"))
            out.append("=" * 78)
            if lines:
                for e in explain.split("\n"):
                    out.append("  " + e)
                out.append("")
                out.extend("  " + l for l in lines)
            out.append("")
        return "\n".join(out)


def run(args):
    rep = Report()
    data_dir = args.data or detect_data_folder()
    while not data_dir or not os.path.isdir(data_dir):
        if data_dir:
            print(f"Folder not found: {data_dir}")
        data_dir = input("Paste your Skyrim 'Data' folder path and press Enter:\n> ").strip().strip('"')
    data_dir = os.path.abspath(data_dir)
    game_dir = os.path.dirname(data_dir)
    print(f"Data folder:    {data_dir}")

    # ---- deployment manifests
    deployments = load_deployments(data_dir, game_dir)
    if not deployments:
        print("No vortex.deployment.json found - deploy in Vortex first.")
        return None
    staging = args.staging or next((d.get("stagingPath") for d in deployments
                                    if d.get("stagingPath")), None)
    print(f"Staging folder: {staging}")

    deployed_by = {}                     # normalized path in Data -> mod folder
    winners = collections.defaultdict(set)
    for d in deployments:
        prefix = norm(os.path.relpath(d["_folder"], data_dir)) if d["_folder"] != data_dir else ""
        for f in d.get("files", []):
            key = norm(f["relPath"])
            if prefix and prefix != ".":
                key = prefix + "/" + key       # game-root deployments
            deployed_by[key] = f["source"]
            winners[f["source"]].add(norm(f["relPath"]))

    # ---- runtime
    if args.runtime:
        runtime = tuple(int(x) for x in args.runtime.split("."))[:3]
    else:
        runtime = detect_runtime(game_dir)
    print(f"Game version:   {'.'.join(map(str, runtime)) if runtime else 'unknown'}")
    print("Scanning staging folder (can take a minute)...")

    # ---- staging scan
    staged = {}
    if staging and os.path.isdir(staging):
        staged = scan_staging(staging)
    else:
        rep.add("Staging folder not found",
                "Some checks were skipped because the staging folder could not be read.",
                [str(staging)], "INFO")

    # ---------- check: duplicate installs (same Nexus mod, overlapping files)
    by_id = collections.defaultdict(list)
    for folder in staged:
        name, mod_id = parse_vortex_name(folder)
        if mod_id:
            by_id[mod_id].append(folder)
    dup_lines = []
    for mod_id, folders in sorted(by_id.items()):
        enabled = [f for f in folders if f in winners]
        for i in range(len(enabled)):
            for j in range(i + 1, len(enabled)):
                a, b = enabled[i], enabled[j]
                fa, fb = staged[a]["files"], staged[b]["files"]
                if not fa or not fb:
                    continue
                # measured against the BIGGER mod: a small patch that overrides part of
                # its main file is normal; two near-identical file sets are not
                overlap = len(fa & fb) / max(len(fa), len(fb))
                same_name = simplify_name(parse_vortex_name(a)[0]) == simplify_name(parse_vortex_name(b)[0])
                if overlap >= 0.8 or same_name:
                    dup_lines.append(f"Nexus mod {mod_id}  ({overlap:.0%} of files shared)")
                    dup_lines.append(f"    {a}")
                    dup_lines.append(f"    {b}")
    rep.add("Same mod installed twice",
            "Both copies are deployed and share most of their files - usually two\n"
            "versions of one mod. Keep the newer one and remove the other.",
            dup_lines, "PROBLEM")

    # ---------- check: similar mods from different pages that add plugins / SPID files
    def loader_files(folder):
        files = staged[folder]["files"] if folder in staged else winners.get(folder, set())
        return sorted(f for f in files if "/" not in f and
                (f.endswith(PLUGIN_EXTS) or f.endswith(("_distr.ini", "_kid.ini", "_swap.ini"))))

    active = sorted(winners)
    simple = {m: simplify_name(parse_vortex_name(m)[0]) for m in active}
    ids = {m: parse_vortex_name(m)[1] for m in active}
    sim_lines = []
    for i, a in enumerate(active):
        sa = simple[a]
        if len(sa.split()) < 2 or not loader_files(a):
            continue
        for b in active[i + 1:]:
            sb = simple[b]
            if ids[a] and ids[a] == ids[b]:
                continue
            if len(sb.split()) < 2 or not loader_files(b):
                continue
            if sa in GENERIC_NAMES or sb in GENERIC_NAMES:
                continue
            short, long_ = (sa, sb) if len(sa) <= len(sb) else (sb, sa)
            extra = long_[len(short):].split()
            if extra and (set(extra) & ADDON_WORDS or all(w.isdigit() for w in extra)):
                continue    # "X Patches", "X Addon", "X 2" - a companion or sequel, not a copy
            has_plugin_a = any(f.endswith(PLUGIN_EXTS) for f in loader_files(a))
            has_plugin_b = any(f.endswith(PLUGIN_EXTS) for f in loader_files(b))
            if has_plugin_a != has_plugin_b:
                continue    # one is only .ini config for the other's plugin - an add-on
            if sa == sb or long_.startswith(short + " "):
                sim_lines.append(f"{a}")
                sim_lines.append(f"    {', '.join(loader_files(a))}")
                sim_lines.append(f"{b}")
                sim_lines.append(f"    {', '.join(loader_files(b))}")
                sim_lines.append("-" * 40)
    rep.add("Similar mods both adding plugins or distribution files",
            "These have near-identical names, come from different Nexus pages, and both\n"
            "load plugins or SPID/KID files. They may do the same job twice. Check whether\n"
            "one replaces the other (e.g. 'X' vs 'X and Extras').",
            sim_lines, "REVIEW")

    # ---------- check: enabled but fully overwritten / disabled
    overwritten, disabled, mostly = [], [], []
    disabled_size = 0
    for folder, info in staged.items():
        files = info["files"]
        if not files:
            continue
        won = winners.get(folder, set())
        if won:
            lost = len(files) - len(won & files)
            if len(files) >= 10 and lost / len(files) >= 0.9:
                mostly.append((lost / len(files), folder, len(won & files), len(files)))
            continue
        # none of its files are deployed from it: disabled, or every file lost
        provided = sum(1 for f in files if f in deployed_by)
        if provided == len(files):
            others = collections.Counter(deployed_by[f] for f in files)
            top = ", ".join(m for m, _ in others.most_common(2))
            line = f"{folder}\n      every file comes from: {top}"
            my_id = parse_vortex_name(folder)[1]
            if my_id and any(parse_vortex_name(m)[1] == my_id for m in others):
                line += "\n      ^ same Nexus mod - probably an older copy left installed"
            overwritten.append(line)
        else:
            disabled.append((info["size"], folder))
            disabled_size += info["size"]
    rep.add("Replaced mods (every file now comes from another mod)",
            "Usually an old version left behind after updating, or a feature that was merged\n"
            "into another mod (e.g. Community Shaders now includes many of its add-ons).\n"
            "If it's disabled it's just taking space; if it's enabled it does nothing.\n"
            "Either way it is normally safe to remove.",
            overwritten, "REVIEW")
    rep.add("Mods that are mostly overwritten (90%+ of files)",
            "Only a few of this mod's files win their conflicts. Check that's intended.",
            [f"{folder}   ({w}/{t} files used)" for _, folder, w, t in sorted(mostly, reverse=True)],
            "INFO")
    rep.add(f"Disabled mods still in staging  ({len(disabled)} mods, {human_size(disabled_size)})",
            "These are installed in Vortex but not deployed. Remove any you don't plan\n"
            "to use again to free up space.",
            [f"{human_size(s):>10}  {f}" for s, f in sorted(disabled, reverse=True)], "INFO")

    # ---------- check: SKSE plugins vs game version
    skse_dir = os.path.join(data_dir, "SKSE", "Plugins")
    has_addrlib = runtime and os.path.isfile(os.path.join(
        skse_dir, f"versionlib-{runtime[0]}-{runtime[1]}-{runtime[2]}-0.bin"))
    bad_dll, se_dll, addr_missing = [], [], []
    if runtime and os.path.isdir(skse_dir):
        target = pack_version(*runtime)
        for f in sorted(os.listdir(skse_dir)):
            if not f.lower().endswith(".dll"):
                continue
            path = os.path.join(skse_dir, f)
            owner = deployed_by.get(norm(f"skse/plugins/{f}"), "not from Vortex")
            try:
                info = read_skse_dll(path)
            except (OSError, ValueError, struct.error) as e:
                bad_dll.append(f"{f}  - could not be read ({e})   [{owner}]")
                continue
            if info["kind"] == "se-only":
                se_dll.append(f"{f}   [{owner}]")
            elif info["kind"] == "ae":
                if target in info["compatible"]:
                    continue
                if info["flags"] & 0x1:            # uses Address Library
                    if not has_addrlib:
                        addr_missing.append(f"{f}   [{owner}]")
                    continue
                if info["flags"] & 0x2:            # signature scanning
                    continue
                built = ", ".join(unpack_version(v) for v in info["compatible"]) or "unknown"
                bad_dll.append(f"{f}  - built for {built}   [{owner}]")
        rt = ".".join(map(str, runtime))
        rep.add(f"SKSE plugins built for a different game version (you run {rt})",
                "These will not load (SKSE skips them) or can crash. Download the build\n"
                "that matches your game version, or remove the mod.",
                bad_dll, "PROBLEM")
        rep.add("SKSE plugins for old Skyrim SE (1.5.97) only",
                "These only work on 1.5.97. On your version SKSE refuses to load them,\n"
                "so they do nothing. Look for an AE / 1.6 version of the mod.",
                se_dll, "PROBLEM")
        rep.add("Address Library missing for your game version",
                f"These plugins need versionlib-{rt.replace('.', '-')}-0.bin from 'Address Library\n"
                "for SKSE Plugins' (All in one, Anniversary Edition).",
                addr_missing, "PROBLEM")

    # ---------- check: plugin masters
    ptxt = args.plugins or plugins_txt_path()
    on_disk = {}
    for f in os.listdir(data_dir):
        if f.lower().endswith(PLUGIN_EXTS):
            on_disk[f.lower()] = f
    enabled = None
    if ptxt and os.path.isfile(ptxt):
        enabled = []
        with open(ptxt, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("*"):
                    enabled.append(line[1:].lower())
    implicit = set(BASE_MASTERS)
    ccc = os.path.join(game_dir, "Skyrim.ccc")
    if os.path.isfile(ccc):
        with open(ccc, encoding="utf-8", errors="replace") as fh:
            implicit |= {l.strip().lower() for l in fh if l.strip()}
    check = enabled if enabled is not None else list(on_disk)
    active_set = set(enabled or on_disk) | implicit
    mast_lines = []
    for p in check:
        if p not in on_disk:
            if enabled is not None:
                mast_lines.append(f"{p}  - enabled in plugins.txt but the file isn't in Data")
            continue
        try:
            masters = read_plugin_masters(os.path.join(data_dir, on_disk[p]))
        except (OSError, ValueError, struct.error) as e:
            mast_lines.append(f"{on_disk[p]}  - could not be read ({e})")
            continue
        missing = [m for m in masters if m.lower() not in on_disk]
        off = [m for m in masters if m.lower() in on_disk and m.lower() not in active_set]
        owner = deployed_by.get(norm(on_disk[p]), "not from Vortex")
        if missing:
            mast_lines.append(f"{on_disk[p]}  - MISSING: {', '.join(missing)}   [{owner}]")
        if off:
            mast_lines.append(f"{on_disk[p]}  - DISABLED master: {', '.join(off)}   [{owner}]")
    rep.add("Plugins missing their masters",
            "A plugin whose required master is missing or disabled crashes the game at\n"
            "the main menu or causes broken records. Install/enable the master or\n"
            "disable the plugin." + ("" if enabled is not None else
            "\n(plugins.txt not found - checked every plugin in Data instead)"),
            mast_lines, "PROBLEM")

    # ---------- check: files in Data not managed by Vortex
    unmanaged = collections.defaultdict(list)
    vanilla = re.compile(r"^(skyrim( - [^/]+)?\.(bsa|esm)|update\.(esm|bsa)|dawnguard\.(esm|bsa)|"
                         r"hearthfires\.(esm|bsa)|dragonborn\.(esm|bsa)|cc[^/]*\.(esl|esm|bsa)|"
                         r"_resourcepack\.(esl|bsa)|marketplace[^/]*|video/.*|strings/.*|"
                         r"vortex\.deployment.*\.json|__folder_managed_by_vortex)$")
    generated = collections.defaultdict(list)
    for dirpath, _, filenames in os.walk(data_dir):
        for f in filenames:
            if f.lower() in IGNORED_STAGING_FILES:          # Vortex's own marker files
                continue
            rel = norm(os.path.relpath(os.path.join(dirpath, f), data_dir))
            if rel in deployed_by or vanilla.match(rel):
                continue
            kind = next((label for rx, label in KNOWN_OUTPUT if rx.match(rel)), None)
            if kind:
                generated[kind].append(rel)
                continue
            top = rel.split("/")[0] if "/" in rel else "(Data folder itself)"
            unmanaged[top].append(rel)

    def grouped(groups, show):
        lines = []
        for top, files in sorted(groups.items(), key=lambda x: -len(x[1])):
            lines.append(f"{top}   {len(files)} file(s)")
            for f in sorted(files)[:show]:
                lines.append(f"      {f}")
            if len(files) > show:
                lines.append(f"      ... and {len(files) - show} more")
        return lines

    total_um = sum(len(v) for v in unmanaged.values())
    rep.add(f"Files in Data that Vortex doesn't manage  ({total_um} files)",
            "Leftovers from manual installs or old mods. SKSE's own scripts (scripts/*.pex)\n"
            "are expected if you installed SKSE by hand. Anything else you don't recognise\n"
            "may be stale and silently overriding your mods - especially meshes/textures.",
            grouped(unmanaged, 10), "REVIEW")
    rep.add(f"Tool output and caches in Data  ({sum(len(v) for v in generated.values())} files)",
            "Made by tools or the game itself, not by mods. Normal to have; listed so they\n"
            "don't clutter the section above.",
            grouped(generated, 2), "INFO")

    header = (f"Skyrim Mod Checker v{VERSION}  -  "
              f"{datetime.datetime.now():%Y-%m-%d %H:%M}\n"
              f"Data:    {data_dir}\nStaging: {staging}\n"
              f"Game:    {'.'.join(map(str, runtime)) if runtime else 'unknown'}\n"
              f"Mods deployed: {len(winners)}   Mods in staging: {len(staged)}\n"
              "This tool only reads files; it changes nothing.")
    return rep.text(header)


def main():
    ap = argparse.ArgumentParser(description="Find redundant or broken mods in a Vortex Skyrim setup.")
    ap.add_argument("--data", help="Skyrim Data folder")
    ap.add_argument("--staging", help="Vortex staging folder (default: read from deployment file)")
    ap.add_argument("--runtime", help="game version, e.g. 1.6.1170 (default: from skse64_*.dll)")
    ap.add_argument("--plugins", help="path to plugins.txt")
    ap.add_argument("--out", help="report file (default: ModChecker_Report.txt next to the program)")
    ap.add_argument("--no-pause", action="store_true", help="don't wait for Enter at the end")
    args = ap.parse_args()

    print(f"Skyrim Mod Checker v{VERSION}\n")
    try:
        text = run(args)
        if text:
            base = os.path.dirname(sys.executable if getattr(sys, "frozen", False)
                                   else os.path.abspath(__file__))
            out = args.out or os.path.join(base, "ModChecker_Report.txt")
            with open(out, "w", encoding="utf-8") as fh:
                fh.write(text)
            print("\n" + text.split("\n\n")[1] if "\n\n" in text else "")
            print(f"\nFull report saved to:\n  {out}")
            if os.name == "nt" and not args.no_pause:
                os.startfile(out)
    except KeyboardInterrupt:
        pass
    except Exception as e:  # keep the window open so the error can be read
        import traceback
        traceback.print_exc()
        print(f"\nSomething went wrong: {e}")
    if not args.no_pause:
        input("\nPress Enter to close.")


if __name__ == "__main__":
    main()
