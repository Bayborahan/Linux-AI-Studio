"""
Linux AI Studio — Ajan Terminali Komut Güvenlik Denetleyici (Saf Python)
Shell komutlarını tırnak/zincir/yönlendirme farkındalığıyla analiz eder ve
'Güvenli Otonom' modunda yalnızca salt-okunur / zararsız komutların
otomatik çalışmasına izin verir.
"""
import os
import re
import shlex
from dataclasses import dataclass
from core.i18n import i18n


@dataclass(frozen=True)
class CommandSafetyResult:
    is_safe_auto: bool
    is_sudo: bool
    requires_confirmation: bool
    risk_level: str  # "low" | "medium" | "high" | "critical"
    reasons: tuple


_PRIV_ESC_CMDS = {"sudo", "doas", "pkexec", "su"}

_WRAPPER_CMDS = {
    "env", "command", "builtin", "time", "nice", "ionice",
    "nohup", "timeout", "stdbuf", "setsid", "chrt", "taskset",
}

_CRITICAL_CMDS = {
    "rm", "unlink", "shred", "dd", "mkfs", "fdisk", "sfdisk", "cfdisk",
    "parted", "wipefs", "blkdiscard", "reboot", "shutdown", "poweroff",
    "halt", "init", "telinit", "userdel", "passwd", "chpasswd", "visudo",
    "iptables", "ip6tables", "nft", "ufw", "firewall-cmd",
}

_MUTATING_CMDS = {
    "rmdir", "truncate", "mv", "cp", "ln", "install", "tee", "patch",
    "chmod", "chown", "chgrp", "chattr", "setfacl", "mount", "umount",
    "fsck", "kill", "pkill", "killall", "skill", "service",
    "modprobe", "rmmod", "insmod", "at", "batch",
    "apt", "apt-get", "dpkg", "dnf", "yum", "pacman", "zypper", "rpm",
    "snap", "flatpak", "pip", "pip3", "npm", "yarn", "pnpm", "cargo",
    "nc", "ncat", "netcat", "socat", "rsync", "scp", "sftp",
    "xargs", "eval", "exec", "source", ".",
}

_SHELL_AND_INTERPRETER_CMDS = {
    "sh", "bash", "zsh", "dash", "fish", "ksh", "csh", "tcsh",
    "python", "python3", "python2", "node", "nodejs", "perl", "ruby", "php", "lua",
}

_GIT_READONLY_SUBCMDS = {
    "status", "log", "diff", "show", "rev-parse", "ls-files", "ls-tree",
    "describe", "shortlog", "blame", "grep", "reflog", "cat-file",
}

_SYSTEMCTL_READONLY_SUBCMDS = {
    "status", "is-active", "is-enabled", "is-failed", "list-units",
    "list-unit-files", "list-timers", "list-sockets", "show", "cat",
}

_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")


def _strip_single_quoted(text: str) -> str:
    """Tek tırnak içi sabit metinleri boşlukla maskeler (shell yorumlamadığı için)."""
    out = []
    in_sq = False
    in_dq = False
    esc = False
    for ch in text:
        if esc:
            out.append(" " if in_sq else ch)
            esc = False
            continue
        if ch == "\\" and not in_sq:
            esc = True
            out.append(ch)
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            out.append("'")
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            out.append('"')
            continue
        out.append(" " if in_sq else ch)
    return "".join(out)


def _strip_all_quoted(text: str) -> str:
    """Hem tek hem çift tırnak içindeki metinleri maskeler (operatör tespiti için)."""
    out = []
    in_sq = False
    in_dq = False
    esc = False
    for ch in text:
        if esc:
            out.append(" ")
            esc = False
            continue
        if ch == "\\" and not in_sq:
            esc = True
            out.append(" ")
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            out.append("'")
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            out.append('"')
            continue
        out.append(" " if (in_sq or in_dq) else ch)
    return "".join(out)


def _split_shell_segments(command: str) -> list:
    """Tırnak dışındaki &&, ||, ;, |, &, yeni satır ayırıcılarından komutu böler."""
    segments = []
    buf = []
    in_sq = False
    in_dq = False
    esc = False
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if esc:
            buf.append(ch)
            esc = False
            i += 1
            continue
        if ch == "\\" and not in_sq:
            buf.append(ch)
            esc = True
            i += 1
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            buf.append(ch)
            i += 1
            continue

        if not in_sq and not in_dq:
            two = command[i:i + 2]
            if two in ("&&", "||"):
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf = []
                i += 2
                continue
            if ch in (";", "|", "\n"):
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf = []
                i += 1
                continue
            # Tek '&' yalnızca yönlendirme (&>, >&) değilse arka plan ayırıcısıdır
            if ch == "&":
                prev_ch = command[i - 1] if i > 0 else ""
                next_ch = command[i + 1] if i + 1 < n else ""
                if prev_ch not in (">", "<") and next_ch != ">":
                    seg = "".join(buf).strip()
                    if seg:
                        segments.append(seg)
                    buf = []
                    i += 1
                    continue

        buf.append(ch)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments


def _has_unsafe_redirection(unquoted: str) -> bool:
    """Zararsız 2>/dev/null ve 2>&1 dışındaki tüm çıktı yönlendirmelerini tespit eder."""
    cleaned = re.sub(r"(?:^|\s)(?:[12]?>\s*/dev/null|2>&1|1>&2)(?=\s|$|[;|&])", " ", unquoted)
    return bool(re.search(r"(?:>>|>\||&>|(?<![<&])>)", cleaned))


def _extract_cmd_and_args(segment: str):
    """Segmentteki ortam değişkenlerini ve sarmalayıcı komutları atlayarak asıl komutu döndürür."""
    tokens = shlex.split(segment, posix=True)
    idx = 0
    saw_sudo = False
    while idx < len(tokens):
        tok = tokens[idx]
        if _ENV_ASSIGN_RE.match(tok):
            idx += 1
            continue
        base = os.path.basename(tok).lower()
        if base in _PRIV_ESC_CMDS:
            saw_sudo = True
            idx += 1
            while idx < len(tokens) and tokens[idx].startswith("-"):
                flag = tokens[idx]
                idx += 1
                if flag in ("-u", "-g", "-p", "-C", "-h", "-r", "-t") and idx < len(tokens):
                    idx += 1
            continue
        if base in _WRAPPER_CMDS:
            idx += 1
            while idx < len(tokens) and tokens[idx].startswith("-"):
                idx += 1
            if base == "timeout" and idx < len(tokens) and re.match(r"^\d+(?:\.\d+)?[smhd]?$", tokens[idx]):
                idx += 1
            continue
        return base, tokens[idx + 1:], saw_sudo
    return "", [], saw_sudo


def _bump_risk(current: str, candidate: str) -> str:
    order = {"low": 0, "medium": 1, "high": 2, "critical": 3}
    return candidate if order[candidate] > order[current] else current


def assess_command_safety(command: str) -> CommandSafetyResult:
    """
    Verilen Linux shell komutunun güvenlik profilini hesaplar.
    'safe' modda yalnızca risk_level == 'low' (is_safe_auto=True) komutlar otomatik çalışmalıdır.
    """
    raw = (command or "").strip()
    if not raw:
        return CommandSafetyResult(False, False, True, "medium", (i18n.tr("logs.safety.empty_cmd"),))

    reasons = []
    risk = "low"
    is_sudo = False

    if ":(){" in raw or re.search(r"/dev/(?:sd[a-z]|nvme\d|hd[a-z]|vd[a-z]|mem|kmem)", raw):
        risk = _bump_risk(risk, "critical")
        reasons.append(i18n.pick("Kritik sistem/cihaz deseni tespit edildi", "Critical system/device pattern detected"))

    sq_masked = _strip_single_quoted(raw)
    if "$(" in sq_masked or "`" in sq_masked:
        risk = _bump_risk(risk, "high")
        reasons.append(i18n.tr("logs.safety.subshell"))

    all_masked = _strip_all_quoted(raw)
    if "<(" in all_masked or ">(" in all_masked:
        risk = _bump_risk(risk, "high")
        reasons.append(i18n.tr("logs.safety.proc_subst"))

    if _has_unsafe_redirection(all_masked):
        risk = _bump_risk(risk, "medium")
        reasons.append(i18n.tr("logs.safety.redirect"))

    segments = _split_shell_segments(raw)
    if not segments:
        return CommandSafetyResult(False, False, True, "medium", (i18n.tr("logs.safety.unparseable_empty"),))

    for seg in segments:
        try:
            cmd, args, seg_sudo = _extract_cmd_and_args(seg)
        except ValueError:
            risk = _bump_risk(risk, "high")
            reasons.append(i18n.tr("logs.safety.unbalanced_quotes"))
            continue

        if seg_sudo:
            is_sudo = True
            risk = _bump_risk(risk, "high")
            reasons.append(i18n.tr("logs.safety.privilege"))

        if not cmd:
            continue

        if cmd in _CRITICAL_CMDS or cmd.startswith("mkfs."):
            risk = _bump_risk(risk, "critical")
            reasons.append(i18n.tr("logs.safety.destructive_cmd", cmd=cmd))
        elif cmd in _MUTATING_CMDS:
            risk = _bump_risk(risk, "high")
            reasons.append(i18n.tr("logs.safety.mutating_cmd", cmd=cmd))
        elif cmd in _SHELL_AND_INTERPRETER_CMDS:
            # Yalnızca --version / -V sorgusu zararsızdır; diğer tüm çağrılar kod yürütebilir
            if not (len(args) == 1 and args[0] in ("--version", "-V", "-v")):
                risk = _bump_risk(risk, "high")
                reasons.append(i18n.tr("logs.safety.shell_interpreter", cmd=cmd))
        elif cmd == "find":
            if any(a in ("-delete", "-exec", "-execdir", "-ok", "-okdir") for a in args):
                risk = _bump_risk(risk, "high")
                reasons.append(i18n.tr("logs.safety.find_exec"))
        elif cmd == "sed":
            if any(a == "-i" or a.startswith("-i") or a == "--in-place" or a.startswith("--in-place=") for a in args):
                risk = _bump_risk(risk, "medium")
                reasons.append(i18n.tr("logs.safety.sed_inplace"))
        elif cmd == "awk" or cmd == "gawk" or cmd == "mawk":
            if "system(" in seg.lower():
                risk = _bump_risk(risk, "high")
                reasons.append(i18n.tr("logs.safety.awk_system"))
        elif cmd == "git":
            sub = next((a for a in args if not a.startswith("-")), "")
            if sub not in _GIT_READONLY_SUBCMDS:
                risk = _bump_risk(risk, "medium")
                reasons.append(i18n.tr("logs.safety.git_mutating", sub=sub or i18n.tr("logs.safety.unknown_sub")))
        elif cmd == "systemctl":
            sub = next((a for a in args if not a.startswith("-")), "")
            if sub not in _SYSTEMCTL_READONLY_SUBCMDS:
                risk = _bump_risk(risk, "high")
                reasons.append(i18n.tr("logs.safety.systemctl_mutating", sub=sub or i18n.tr("logs.safety.unknown_sub")))
        elif cmd == "crontab":
            if "-l" not in args or any(a in ("-r", "-e") for a in args):
                risk = _bump_risk(risk, "high")
                reasons.append(i18n.tr("logs.safety.crontab_mutating"))
        elif cmd == "sysctl":
            if any(a == "-w" or "=" in a for a in args):
                risk = _bump_risk(risk, "high")
                reasons.append(i18n.tr("logs.safety.sysctl_mutating"))
        elif cmd in ("curl", "wget"):
            mut_flags = {"-o", "-O", "--output", "--output-document", "-d", "--data", "--data-raw", "--data-binary", "-F", "--form", "-T", "--upload-file"}
            if any(a in mut_flags or a.startswith("--output=") for a in args) or any(
                args[i] in ("-X", "--request") and i + 1 < len(args) and args[i + 1].upper() not in ("GET", "HEAD")
                for i in range(len(args))
            ):
                risk = _bump_risk(risk, "medium")
                reasons.append(i18n.tr("logs.safety.network_write", cmd=cmd))

    uniq_reasons = tuple(dict.fromkeys(reasons))
    is_safe = (risk == "low") and (not is_sudo)
    return CommandSafetyResult(
        is_safe_auto=is_safe,
        is_sudo=is_sudo,
        requires_confirmation=not is_safe,
        risk_level=risk,
        reasons=uniq_reasons,
    )


def should_auto_run(command: str, permission_mode: str = "safe", auto_run: bool = True) -> tuple:
    """
    Ajan terminal kartı için (will_auto_run: bool, safety: CommandSafetyResult) döndürür.
    """
    safety = assess_command_safety(command)
    if not auto_run or permission_mode == "manual":
        return False, safety
    if permission_mode == "full":
        return (not safety.is_sudo), safety
    return safety.is_safe_auto, safety
