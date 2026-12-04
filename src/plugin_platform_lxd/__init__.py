"""LXC / LXD for Liminal (the user, 2026-11-08: "LXC/LXD plugins and LIBVIRT plugin for virtualization"; of the Linux
plugins: "make sure its compatable with systemd/openrc ... make sure its compatible with major distributions and gentoo
linux"): Incus (LXD's community fork), LXD or classic LXC, whichever this machine has, on the Linux the platform runs
on and nowhere else: a machine of its own, or a WSL distribution the platform runs inside (0.3.0; the user,
2026-11-15: "wsl and firewall linux should always work under linux, if wsl prevents or misses some capability this
should reflect in the plugin": inside WSL its page ends with what WSL changes for containers and virtual machines,
`under_wsl`). On Windows and on macOS it runs no command at all (the library's machines.linux.why_not_native), asks
nothing and offers no setup; a platform on Windows never reaches into a WSL distribution from outside (the user,
2026-11-08: "it's not for administrating WSL instances").

Read through the client's JSON (`incus`, or LXD's `lxc`, `--format json`): the instances (containers and virtual
machines: state, IPv4, image, profiles, snapshots), the images, the profiles, the storage pools and the networks;
classic LXC through `lxc-ls --fancy` and `lxc-snapshot -L`. Changed only when asked, through the platform page's
confirmed forms or this command line: an instance started, stopped or restarted, a snapshot taken; a snapshot restored
and an instance deleted, each asked a second time (accept). The daemon's services under systemd, OpenRC or SysV scripts
(incus, Alpine's incusd, lxd, the snap's snap.lxd.daemon, LXCFS, classic LXC's lxc and lxc-net) are shown, and started
only when asked; none is ever stopped. Nothing is started by a read either: a daemon that is idle (systemd's socket
listening, the daemon not running) is read once the user asks (Read now), since connecting starts it.

The commands run as the platform's user when it is in incus-admin (Incus) or lxd (LXD), plainly when the platform is
root, else as root through the library's linux.Shell (sudo -n, never a password asked); when none of that works the
status says how to give the rights. Classic LXC's containers are root's: root, or sudo -n.

    python -m plugin_platform_lxd status [--wake] | wake | start|stop|restart NAME [--project P]
        | snapshot NAME [SNAPSHOT] [--project P] | restore NAME SNAPSHOT [--project P] [--yes]
        | delete NAME [--project P] [--yes] | service UNIT start | run -- ARGS...

Since 0.4.0 it hosts Liminal's services (liminal-libs 1.93.0's ContainerHost, the one "run a service" interface;
service-containers-design §4.4, the networking design's §5.6 and §5.7): Incus' own OCI instances where the daemon has
`instance_oci` and the host skopeo and umoci (`incus-oci`), otherwise Docker inside one `liminal-oci` system container
(`lxd-docker`, decision 15 a), set up on your approval as a job on its page; each service on a Liminal bridge of its own
with the subnet the firewall plugin hands out (N25 a). A service plugin's plan is in this plugin's words and approved on
its page; the grant once per service plugin and target; `boot.autostart=false` said outright; nothing started while its
daemon is idle or stopped, or liminal-oci is; its "page" services stopped with the platform and when it is turned off.
Classic LXC is not offered (no proxy devices or custom volumes of its own); on Windows and macOS it is "not for this
machine", asking nothing.
"""
from __future__ import annotations

import os
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass

from liminal_libs.machines import linux
from liminal_libs.machines.containerhost import ContainerHost, Outside
from liminal_libs.machines import containers as C
from liminal_libs.machines.containers import Target
from liminal_libs.machines.linux import Shell
from liminal_libs.machines.plugin import CommandError

from . import apis as cards
from . import inventory as inv_mod
from . import services as svcs
from .inventory import Inventory, parse as parse_read, parse_lxc, read_script
from .system import (PROBE, PROCESS, SOCKETS, Probe, distribution, init_words, install_words, looks_like_version,
                     parse as parse_probe)

__version__ = "0.4.5"
SUDO_S = 300.0  # sudo -n's answer kept this long: a refusal is logged by sudo each time it is asked
NAMES = {"incus": "Incus", "lxd": "LXD", "lxc": "LXC"}
TOOL = {"incus": "incus", "lxd": "lxc", "lxc": "lxc-ls"}
GROUP = {"incus": "incus-admin", "lxd": "lxd"}  # the group whose members drive the daemon without root
POWER = ("start", "stop", "restart")
DONE = {"start": "started", "stop": "stopped", "restart": "restarted"}
STOP_S = 60  # a clean shutdown waited for this long
TIMEOUTS = {"start": 180.0, "stop": STOP_S + 60.0, "restart": 2 * STOP_S + 60.0}
CHANGE_S = 600.0  # a snapshot, a restore or a delete (a dir pool copies the whole disk)
READ_S = 120.0
SERVICE_S = 120.0
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
UNIT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._-]{0,127}$")
DENIED = ("permission denied", "needed permissions", "not authorized", "a password is required", "forbidden")
CONTEXT_S = 5.0  # one look serves a page's status and the services' read made with it
LXC_WORDS = ("classic LXC is not offered for Liminal's services: it has no proxy devices or custom volumes of its own "
             "(Incus or LXD is)")
LINUX_LAN = ("a proxy device listens on every address of this machine (a socket of its own: firewall-linux decides who "
             "reaches it)")
WSL_LAN = ("a proxy device listens inside this WSL distribution: Windows reaches it at 127.0.0.1 through WSL's relay; "
           "your network does not (WSL runs in NAT mode): the Windows firewall's Expose… brings a port proxy for it "
           "(decision 2)")


class LxdError(CommandError):
    """LXC / LXD refused or failed, in words; `denied`: for want of the rights."""


class Refusal(ValueError):
    """A change not made, and why: nothing ran. `accept`: the argument that, set, makes it anyway (the platform's page
    asks it as a second, explicit confirmation; the command line's --yes)."""

    def __init__(self, message: str, accept: str | None = None):
        super().__init__(message)
        self.accept = accept


def _kvm_there() -> bool:
    return os.path.exists("/dev/kvm")


def under_wsl() -> dict | None:
    """What running inside a WSL distribution changes for containers and virtual machines, as a table for the page (0.3.0; the user,
    2026-11-15: "if wsl prevents or misses some capability this should reflect in the plugin"). None on a machine of
    its own, and with a library that does not say (before liminal-libs 1.57.0, which refused a WSL kernel)."""
    said = getattr(linux, "wsl", None)
    name = said() if said is not None else ""
    if not name:
        return None
    generation = linux.wsl_generation()
    rows = [["This Linux", f"WSL {generation or 2}: {name}", "a WSL distribution on Windows: its kernel is WSL's"]]
    if generation == 1:
        rows.append(["Containers", "none", "WSL 1 has neither the namespaces nor the control groups a container needs: none can "
                                           "run in this distribution"])
    else:
        rows.append(["Containers", "the kernel's own", "WSL 2's kernel has the namespaces and control groups containers need"])
        kvm = _kvm_there()
        rows.append(["Virtual machines", "/dev/kvm is here" if kvm else "no /dev/kvm",
                     "instances of the virtual machine type run on the processor itself" if kvm else
                     "an instance of the virtual machine type needs KVM (containers do not). WSL 2 gives /dev/kvm when the "
                     "processor has virtualization and Windows passes it on (`nestedVirtualization=true` under `[wsl2]` in "
                     ".wslconfig, its default on Windows 11; then `wsl --shutdown` from Windows)"])
    runs = linux.systemd_runs()
    rows.append(["Init", "systemd" if runs else "not systemd", "the daemon is started as on any Linux" if runs else
                 "Incus and LXD run as systemd units here (LXD's snap needs systemd too): `[boot]` `systemd=true` in "
                 "/etc/wsl.conf turns systemd on (then `wsl --shutdown` from Windows)"])
    rows.append(["Running", "while Windows keeps it started",
                 "Windows stops a WSL distribution once nothing uses it: its containers and virtual machines stop with it"])
    return {"title": "Under WSL", "note": "What running inside a WSL distribution changes for this plugin.",
            "columns": [{"title": "What"}, {"title": "Here"}, {"title": "What it means"}], "rows": rows}


def why_not_native(system: str | None = None, release: str | None = None, env=None) -> str:
    """Why the machine the platform runs on is not one this plugin is for, in words ("" on Linux; a WSL distribution
    included with liminal-libs 1.57.0): the library's check (shared with the Linux administration and firewall plugins)."""
    return linux.why_not_native("LXC / LXD", system, release, env)


def yes(value) -> bool:
    return value is True or str(value).strip().lower() in ("true", "yes", "1", "on")


def given(value) -> bool:
    return value is not None and str(value).strip() != ""


def checked(value, what: str) -> str:
    """A name as Incus, LXD and LXC take it (letters, digits, dots, dashes, underscores; never a leading dash)."""
    name = str(value if value is not None else "").strip()
    if not NAME.match(name):
        raise Refusal(f"{name!r} is not {what}: letters, digits, dots, dashes and underscores, at most 63, starting with a letter or digit")
    return name


def project_of(value) -> str | None:
    """A project named (None: the default one)."""
    if not given(value) or str(value).strip() == "default":
        return None
    return checked(value, "a project's name")


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def size(n) -> str:
    if n is None:
        return "–"
    v, i, units = float(n), 0, ("B", "KB", "MB", "GB", "TB")
    while v >= 1024 and i < len(units) - 1:
        v /= 1024
        i += 1
    return f"{v:.0f} {units[i]}" if i == 0 or v >= 100 else f"{v:.1f} {units[i]}"


def cell(text, sub: str | None = None):
    return {"text": text, "sub": sub} if sub else text


def answer(said: str, out: str = "", ok: bool = True) -> dict:
    """A hook's answer as the platform's page says it: `said`, the command's own lines beneath."""
    return {"said": said, "lines": [line.strip() for line in (out or "").splitlines() if line.strip()][:20], "ok": ok}


def backends(p: Probe) -> list[str]:
    """Incus, LXD (its client is lxc), classic LXC (lxc-ls), in that order: those this machine has."""
    found = []
    if p.tools.get("incus"):
        found.append("incus")
    if p.tools.get("lxc") and looks_like_version(p.versions.get("lxc", "")):
        found.append("lxd")
    if p.tools.get("lxc-ls"):
        found.append("lxc")
    return found


def software(p: Probe, backend: str) -> str:
    words = f"{NAMES[backend]} {p.versions.get(TOOL[backend], '')}".strip()
    if backend == "lxd":
        snap = bool(p.snap) or p.tools.get("lxc", "").startswith("/snap/")
        words += (f" (the snap, {p.snap[2]})" if p.snap else " (the snap)") if snap else " (packages)"
    elif backend == "lxc":
        words += " (classic LXC's tools)"
    return words


def daemon_state(p: Probe, backend: str) -> tuple[str, str]:
    """The daemon's state and what says it: running | idle (its socket listens, the daemon is not running: the first
    client starts it) | stopped | unknown (none of its services known here) | none (classic LXC has no daemon)."""
    if backend == "lxc":
        return "none", ""
    mains = [u for u in p.units.values() if u.known and u.known.backend == backend and u.known.daemon]
    up = [u.name for u in mains if u.state in ("running", "starting")]
    if up or PROCESS[backend] in p.daemons:
        return "running", up[0] if up else PROCESS[backend]
    listening = [u.name for u in p.units.values() if u.known and u.known.backend == backend and u.known.socket and u.state == "listening"]
    listening += [s for s in SOCKETS[backend] if s in p.sockets]
    if listening:
        return "idle", listening[0]
    if mains:
        return "stopped", mains[0].name
    return "unknown", ""


@dataclass(frozen=True)
class Access:
    """How the commands run: `kind` root | group | sudo | restricted (Incus's incus group: the user's own project)
    | none; `as_root` through sudo -n (when the platform is not root); `words` it in words; `how` the rights given."""
    kind: str
    as_root: bool
    words: str
    how: str = ""


def access_of(p: Probe, backend: str, sudo) -> Access:
    """The rights the platform has over `backend` here; `sudo()` asks whether sudo -n works (only when it matters)."""
    user = p.user or "the platform's user"
    group = GROUP.get(backend)
    if group:
        how = (f"add {user} to {group} (sudo usermod -aG {group} {user}) and log in again, so the platform runs with the "
               f"group; or run the platform as root; or let sudo run commands for {user} without a password")
    else:
        how = f"classic LXC's containers are root's: run the platform as root, or let sudo run commands for {user} without a password"
    if p.root:
        return Access("root", False, "the platform runs as root", how)
    if group and group in p.groups:
        return Access("group", False, f"{user} is in {group}: commands as {user}, no sudo", how)
    later = bool(group) and group in p.member  # given after this login: the process has it once started anew
    after = f"; {user} was added to {group} after this login: started from a new login, the platform needs no sudo" if later else ""
    if sudo():
        return Access("sudo", True, (f"{user} is not in {group}: commands as root through sudo -n" if group
                                     else "commands as root through sudo -n") + after, how)
    if backend == "incus" and "incus" in p.groups:
        return Access("restricted", False, f"{user} is in incus, not incus-admin: {user}'s own project only (incus-user); "
                                           f"incus-admin gives the machine's" + after, how)
    if later:
        return Access("none", True, f"{user} was added to {group} after this login, and sudo asks for a password: log in "
                                    "again and start the platform from that login, so it runs with the group", how)
    lead = (f"{user} is neither root nor in {group}, and sudo asks for a password" if group
            else f"{user} is not root, and sudo asks for a password")
    return Access("none", True, f"{lead}: {how}", how)


@dataclass(frozen=True)
class Context:
    """One look at this machine: its probe, the software driven (`backend`, None when none is installed) and the
    others installed, the rights, the daemon's state."""
    shell: Shell
    probe: Probe
    backend: str | None
    others: tuple = ()
    access: Access | None = None
    daemon: str = "none"
    daemon_by: str = ""

    @property
    def client(self) -> str:
        return self.probe.tools.get(TOOL[self.backend], TOOL[self.backend]) if self.backend else ""

    @property
    def title(self) -> str:
        return NAMES.get(self.backend or "", "LXC / LXD")


def start_command(init: str, unit: str) -> list[str]:
    if init == "openrc":
        return ["rc-service", unit, "start"]
    if init == "sysvinit":
        return ["service", unit, "start"]
    return ["systemctl", "start", unit]


def daemon_words(ctx: Context) -> str:
    state, by = ctx.daemon, ctx.daemon_by
    if state == "running":
        return f"running ({by})" if by else "running"
    if state == "idle":
        return f"idle: {by} listens and starts the daemon for the first client; read when asked (Read now)"
    if state == "stopped":
        return f"stopped ({by}): Start… under Daemons starts it"
    if state == "none":
        return "none: classic LXC's tools work on their own"
    return "not known: none of its services was found here, so it is read directly"


class LxdPlugin(ContainerHost):
    """Incus, LXD or classic LXC on the Linux the platform runs on: read, and changed only when asked; and since 0.4.0
    the one "run a service" interface (liminal-libs 1.93.0's ContainerHost) on Incus or LXD there."""

    name = "lxd"
    title = "LXC / LXD"
    about = ("Incus, LXD or classic LXC on the Linux the platform runs on (a WSL distribution it runs inside too): the "
             "containers and virtual machines, their snapshots, the images, profiles, storage pools, networks and the "
             "daemon's services; changed only when asked")
    api = "2.2"
    # what it attaches to (plugin API 2.2): Incus, LXD, classic LXC's tools, and the Linux services and rights it reads and
    # starts the daemons through (apis.py: each one's pages, parts and calls)
    apis = cards.APIS
    order = 705  # the machine's own instances: WSL's on Windows (700-702), LXC / LXD and libvirt on Linux
    ICON = "lxd"  # LXD's logo, a cube of small cubes (icons.js, liminal-libs 1.33.0)
    SECTION = "virtualization"  # drawn under the platform's Virtualization plugins (liminal-platform 0.26.0)
    RUNTIME = "lxd"
    HOOKS = (*ContainerHost.HOOKS, "power", "snapshot", "restore", "delete", "service", "wake", "setup_oci")
    # its own changes, from its page alone (0.4.0; the networking design's §8.1, N1 a): no other plugin asks them
    PAGE_ONLY_HOOKS = ("power", "snapshot", "restore", "delete", "service", "wake", "setup_oci")
    JOB_HOOKS = ("setup_oci",)  # liminal-oci's setup runs as a job, its lines followed on the page
    CANCEL_HOOKS = ("setup_oci",)  # and may be asked to stop (its Cancel, the plugin turned off, the platform's stop)

    def __init__(self, shell: Shell | None = None, runner=None, native: str | None = None, service_runner=None,
                 streamer=None, outside: Outside | None = None):
        self._shell = shell
        self._runner = runner
        # (argv, timeout, stdin=, env=, binary=, out=) -> (code, out, err): a service's commands (0.4.0), services.service_run
        # unless given; a test that gives only a shell or a runner has its service commands refused, never run for real
        self._service_runner = service_runner
        self._streamer = streamer  # (argv, timeout, line, stop) -> (code, last lines): services.stream unless given
        self._seen_ctx: tuple[float, Context] | None = None
        self._svc_seen: dict[str, dict] = {}  # a target -> what its services' read found (mechanism, client, pool ...)
        self._full = False  # whether the targets kept were read with the services' read
        self._want_once = False  # the next targets read with the services' read (a guard's)
        self._stopping = threading.Event()
        self._native = native  # a test's word for why_not_native(): "" on a native Linux machine, else why not
        self._woken = False  # an idle daemon read once asked (Read now), until the platform lets the plugin go
        self._sudo: tuple[float, bool] | None = None  # (when, whether sudo -n ran without a password)
        # what the last look and read said (api_facts, plugin API 2.2): kept in one dict its copies share, asked nothing
        self._learned: dict = {}
        ContainerHost.__init__(self, outside or Outside(holders=self._port_holders))

    def not_for_here(self) -> str:
        """Why the machine the platform runs on is not a native Linux one, in words ("" when it is)."""
        return why_not_native() if self._native is None else self._native

    @property
    def shell(self) -> Shell:
        """The commands of the Linux the platform runs on (root through sudo -n); refused anywhere else, and for a WSL
        distribution reached from Windows (a target of `wsl -d`)."""
        note = self.not_for_here()
        if note:
            raise LxdError(note)
        sh = self._shell if self._shell is not None else Shell("local", runner=self._runner)
        if sh.target != "local":
            raise LxdError(f"LXC / LXD is for the Linux the platform runs on, never {sh.where}")
        return sh

    def detach(self) -> None:
        """Let go by the platform: (0.4.0) plans forgotten, and when you turned it off its works cancelled and its
        "page" services stopped (ContainerHost); then an idle daemon is no longer read until asked again, and what was
        learned goes too."""
        self._stopping.set()
        try:
            ContainerHost.detach(self)
        finally:
            self._woken = False
            self._learned.clear()
            self._seen_ctx = None
            self._svc_seen.clear()
            self._full = False
            self._stopping = threading.Event()

    def app_stopping(self) -> None:
        """The platform stops: liminal-oci's setup ends, every service work is cancelled and joined and every "page"
        service stopped (ContainerHost)."""
        self._stopping.set()
        ContainerHost.app_stopping(self)

    def _remember(self, ctx: Context, inv: Inventory | None = None) -> None:
        """What a look (and a read) said, kept for api_facts: no request of its own."""
        p = ctx.probe
        seen = {"at": time.time(), "backend": ctx.backend, "versions": dict(p.versions), "snap": tuple(p.snap),
                "init": init_words(p), "distribution": distribution(p),
                "units": {u.name: u.state for u in p.units.values() if u.known},
                "daemon": daemon_words(ctx) if ctx.backend else "", "rights": ctx.access.words if ctx.access else "",
                "sudo": self._sudo}
        if inv is not None:
            seen["liminal"] = any(i.name.startswith("liminal-") for i in inv.instances)
            seen["read"] = {"instances": len(inv.instances), "running": sum(i.running for i in inv.instances),
                            "snapshots": len(inv.snapshots), "images": len(inv.images), "profiles": len(inv.profiles),
                            "pools": len(inv.pools), "networks": len(inv.networks), "problems": list(inv.problems)}
        elif "read" in self._learned and self._learned.get("backend") == ctx.backend:
            seen["read"] = self._learned["read"]
        self._learned.update(seen)
        if "read" not in seen:  # another backend's last read never stays on this one's card (0.2.1)
            self._learned.pop("read", None)

    def api_facts(self) -> dict:
        """What it learned of its APIs while it ran (plugin API 2.2), asking nothing: the software and its version (the
        snap's too), the daemon and the rights as the last look found them, the last read's counts and troubles; the init
        system, the distribution, the daemons' services and whether sudo -n answered. Nothing looked at yet: {}."""
        seen = dict(self._learned)
        if not seen:
            return {}
        when = time.strftime("%b %d %H:%M:%S", time.localtime(seen["at"]))
        out: dict[str, dict[str, str]] = {}
        backend = seen.get("backend")
        if backend:
            card = {"incus": cards.INCUS, "lxd": cards.LXD, "lxc": cards.LXC}[backend]
            tool = TOOL[backend]
            facts = {"Looked at": when, "Version": seen["versions"].get(tool) or "not said"}
            if backend == "lxd" and seen.get("snap"):
                facts["Snap"] = " ".join(str(x) for x in seen["snap"])
            facts["Daemon"], facts["Rights"] = seen["daemon"], seen["rights"]
            read = seen.get("read")
            if read:
                what = "containers" if backend == "lxc" else "instances"
                facts["Read"] = (f"{read['instances']} {what} ({read['running']} running), {read['snapshots']} snapshots"
                                 + ("" if backend == "lxc" else f", {read['images']} images, {read['profiles']} profiles, "
                                                                f"{read['pools']} pools, {read['networks']} networks"))
                if read["problems"]:
                    facts["Trouble"] = "; ".join(read["problems"])[:200]
            out[card] = facts
        services = {"Looked at": when, "Init system": seen["init"], "Distribution": seen["distribution"]}
        if seen.get("units"):
            services["Services"] = ", ".join(f"{n} {s}" for n, s in sorted(seen["units"].items()))
        sudo = self._sudo or seen.get("sudo")
        if sudo:
            services["sudo -n"] = "answers without a password" if sudo[1] else "asks a password: not used"
        out[cards.SERVICES] = services
        return out

    # -- looking --------------------------------------------------------------------------------------------------
    def _probe(self, sh: Shell) -> Probe:
        found = parse_probe(sh.sh(PROBE, root=False, timeout=60))
        if found.problem:
            raise LxdError(found.problem)
        return found

    def _context(self) -> Context:
        ctx = self._look()
        self._seen_ctx = (time.monotonic(), ctx)
        return ctx

    def _recent_context(self) -> Context:
        """The last look when it is CONTEXT_S old at most (a page's status and its services' tables), else a new one."""
        seen = self._seen_ctx
        if seen is not None and time.monotonic() - seen[0] < CONTEXT_S:
            return seen[1]
        return self._context()

    def _look(self) -> Context:
        sh = self.shell
        p = self._probe(sh)
        found = backends(p)
        if not found:
            ctx = Context(sh, p, None)
            self._remember(ctx)
            return ctx
        backend = found[0]

        def sudo() -> bool:
            now = time.monotonic()
            if self._sudo is None or now - self._sudo[0] > SUDO_S:
                try:
                    sh.run("true", timeout=30)  # sudo -n true: never a password asked
                    self._sudo = (now, True)
                except CommandError:
                    self._sudo = (now, False)
            return self._sudo[1]
        state, by = daemon_state(p, backend)
        ctx = Context(sh, p, backend, tuple(found[1:]), access_of(p, backend, sudo), state, by)
        self._remember(ctx)
        return ctx

    def _ready(self) -> Context:
        """The context for a change or a read asked: refused when nothing is installed or the rights are missing."""
        ctx = self._context()
        if ctx.backend is None:
            raise LxdError(install_words(ctx.probe))
        if ctx.access.kind == "none":
            raise LxdError(ctx.access.words, denied=True)
        return ctx

    def _run(self, ctx: Context, *args: str, timeout: float = READ_S) -> str:
        """A command with the platform's rights over it; a refusal for want of them says how they are given."""
        try:
            return ctx.shell.run(*args, root=ctx.access.as_root, timeout=timeout)
        except CommandError as e:
            text = inv_mod.words_of([str(e)])
            if e.denied or any(d in text.lower() for d in DENIED):
                raise LxdError(f"{text}; {ctx.access.how}", denied=True) from None
            raise LxdError(text) from None

    def _inventory(self, ctx: Context) -> Inventory:
        if ctx.backend == "lxc":
            return parse_lxc(ctx.shell.sh(inv_mod.LXC_SCRIPT, root=ctx.access.as_root, timeout=READ_S))
        script = read_script(ctx.client, all_projects=ctx.access.kind != "restricted")
        return parse_read(ctx.shell.sh(script, root=ctx.access.as_root, timeout=READ_S))

    def present(self) -> bool:
        """Incus, LXD or classic LXC installed on the Linux the platform runs on: never on Windows or macOS."""
        if self.not_for_here():
            return False
        try:
            return bool(backends(self._probe(self.shell)))
        except CommandError:
            return False

    # -- the status -----------------------------------------------------------------------------------------------
    def status(self) -> dict:
        """What the page shows; inside a WSL distribution its tables end with what WSL changes (under_wsl)."""
        st = self._status()
        seen = self._seen_ctx[1] if self._seen_ctx else None
        if st.get("present") and st.get("applies") is not False and seen is not None and seen.backend in ("incus", "lxd"):
            services = self.service_status()  # 0.4.0: Liminal's services, the plans waiting, the service plugins, kept data
            st["tables"] = [*st.get("tables", []), *(services.get("tables") or [])]
            st["forms"] = [*st.get("forms", []), *(services.get("forms") or [])]
            if self._oci_missing():
                st["actions"] = [*st.get("actions", []), {"form": "setup_oci", "title": "Set up for services…",
                                                          "note": f"{svcs.OCI}: Docker inside one system container, "
                                                                  "for Liminal's services (decision 15)"}]
        table = None if st.get("applies") is False else under_wsl()
        if table is not None:
            st["tables"] = [*st.get("tables", []), table]
        return st

    def _status(self) -> dict:
        note = self.not_for_here()
        if note:  # not for this machine at all: asked nothing, no setup offered
            return self.not_here_status(note, tables=[], forms=[], actions=[])
        try:
            ctx = self._context()
        except CommandError as e:
            return {"present": False, "summary": f"cannot be read: {e}", "valid": False, "why": f"cannot be read: {e}",
                    "tables": [], "forms": [], "actions": []}
        p = ctx.probe
        if ctx.backend is None:
            return {"present": False, "summary": "not installed", "distribution": distribution(p), "initSystem": init_words(p),
                    "valid": False, "why": install_words(p), "tables": [], "forms": [], "actions": []}
        soft = software(p, ctx.backend)
        facts = {"software": soft}
        if ctx.others:
            facts["alsoInstalled"] = ", ".join(software(p, b) for b in ctx.others)
        facts.update({"client": ctx.client if ctx.backend != "lxc" else ctx.client.rsplit("/", 1)[0] + "/lxc-*",
                      "daemon": daemon_words(ctx), "rights": ctx.access.words, "initSystem": init_words(p),
                      "distribution": distribution(p)})
        daemons = self._daemons_table(ctx)
        if ctx.access.kind == "none":
            return {"present": True, "summary": f"{soft}: no rights to it here", **facts, "valid": False, "why": ctx.access.words,
                    "tables": [daemons], "forms": [], "actions": []}
        read = ctx.daemon in ("running", "unknown", "none") or (ctx.daemon == "idle" and self._woken)
        try:
            inv = self._inventory(ctx) if read else None
        except CommandError as e:  # the read itself refused (sudo -n for sh, a timeout): said, never raised
            inv = Inventory(problems=[str(e)], denied=e.denied)
        if inv is not None:
            self._remember(ctx, inv)
        problems = []
        if ctx.daemon == "stopped":
            problems.append(f"the {ctx.title} daemon is stopped ({ctx.daemon_by}): Start… under Daemons starts it")
        denied = inv is not None and inv.denied
        if inv is not None:
            problems += inv.problems + ([ctx.access.how] if denied else [])
            facts.update(self._counts(ctx, inv))
        if ctx.daemon == "idle" and not self._woken:
            empty = (f"Not read: the {ctx.title} daemon is idle ({ctx.daemon_by} listens) and a read would start it. "
                     "Read now… reads it; Start… under Daemons starts its service.")
        elif ctx.daemon == "stopped":
            empty = f"Not read: the {ctx.title} daemon is stopped. Start… under Daemons starts it."
        elif inv is not None and inv.problems and not inv.instances:
            empty = f"Not read: {inv.problems[0]}"
        else:
            empty = {"lxc": "No containers yet: lxc-create makes one.",
                     "lxd": "No instances yet: lxc launch ubuntu:24.04 web makes one."}.get(
                         ctx.backend, "No instances yet: incus launch images:debian/12 web makes one.")
        tables = [self._instances_table(ctx, inv, empty), self._snapshots_table(ctx, inv)]
        if ctx.backend != "lxc" and inv is not None:
            tables += [self._images_table(inv), self._profiles_table(inv), self._pools_table(inv), self._networks_table(ctx, inv)]
        tables.append(daemons)
        out = {"present": True, "summary": self._summary(ctx, soft, inv), **facts, "valid": not denied,
               "why": "; ".join(problems) if denied else "", "tables": tables, "forms": self._forms(ctx),
               "actions": [{"form": "wake", "title": "Read now…", "note": "connects to the idle daemon, which starts it"}]
               if ctx.daemon == "idle" and not self._woken else []}
        if problems:
            out["problem"] = "; ".join(problems)
        return out

    @staticmethod
    def _summary(ctx: Context, soft: str, inv: Inventory | None) -> str:
        what = "container" if ctx.backend == "lxc" else "instance"
        if ctx.daemon == "stopped":
            return f"{soft}: the daemon is stopped"
        if inv is None:
            return f"{soft}: the daemon is idle (Read now… reads it)"
        if inv.problems and not inv.instances:
            return f"{soft}: {inv.problems[0]}"
        n, up = len(inv.instances), sum(i.running for i in inv.instances)
        return f"{soft}: {plural(n, what)}, {up} running" if n else f"{soft}: no {what}s yet"

    @staticmethod
    def _counts(ctx: Context, inv: Inventory) -> dict:
        out = {}
        if inv.problems and not inv.instances:
            return out
        n, up = len(inv.instances), sum(i.running for i in inv.instances)
        kinds = Counter(i.kind for i in inv.instances)
        out["instances"] = f"{n}: {up} running" + (" · " + ", ".join(plural(c, k) for k, c in sorted(kinds.items())) if n else "")
        out["snapshots"] = str(len(inv.snapshots))
        projects = sorted({i.project for i in inv.instances} - {"default"})
        if projects:
            out["projects"] = "default, " + ", ".join(projects)
        if ctx.backend != "lxc":
            sizes = [i.size for i in inv.images if i.size]
            out["images"] = f"{len(inv.images)}, {size(sum(sizes))}" if inv.images else "none"
            out["storagePools"] = (", ".join(f"{p.name} ({p.driver})" for p in inv.pools)
                                   or "none yet: incus admin init (lxd init for LXD) sets one up")
            managed = [n for n in inv.networks if n.managed]
            out["networks"] = ", ".join(f"{n.name} ({n.ipv4 or n.type})" for n in managed) or "none of its own"
        return out

    # -- the tables -----------------------------------------------------------------------------------------------
    @staticmethod
    def _values(i) -> dict:
        return {"name": i.name, **({"project": i.project} if i.project != "default" else {})}

    def _instances_table(self, ctx: Context, inv: Inventory | None, empty: str) -> dict:
        lxc = ctx.backend == "lxc"
        rows = []
        for i in (inv.instances if inv else []):
            values = self._values(i)
            sub = " · ".join(x for x in (f"project {i.project}" if i.project != "default" else "", i.description) if x) or None
            power = {"form": "power", "title": "Stop…" if i.running else "Start…",
                     "values": {**values, "action": "stop" if i.running else "start"}, "label": f"Start, stop or restart {i.name}"}
            snap = {"form": "snapshot", "title": "Snapshot…", "values": values, "label": f"Take a snapshot of {i.name}"}
            delete = ({"form": "delete", "title": "Delete…", "values": values, "label": f"Delete {i.name}"} if not i.running
                      else cell("–", "stop it first"))
            ips = ", ".join(i.ipv4) or "–"
            if lxc:
                rows.append([cell(i.name, sub), i.state, "yes" if i.autostart else "no", ips,
                             {True: "yes", False: "no"}.get(i.unprivileged, "–"), power, snap, delete])
            else:
                rows.append([cell(i.name, sub), i.kind, i.state, ips, i.image or "–", ", ".join(i.profiles) or "–", power, snap, delete])
        if lxc:
            columns = [{"title": "Container"}, {"title": "State"}, {"title": "At boot"}, {"title": "IPv4"}, {"title": "Unprivileged"}]
        else:
            columns = [{"title": "Instance"}, {"title": "Type"}, {"title": "State"}, {"title": "IPv4"}, {"title": "Image"}, {"title": "Profiles"}]
        note = ("root's containers (lxc-ls --fancy); a stop waits up to 60 s, then stops it hard" if lxc else
                f"{'every project' if ctx.access.kind != 'restricted' else 'your own project'} ({ctx.client} list --format json); "
                "a stop waits up to 60 s for a clean shutdown")
        return {"title": "Containers" if lxc else "Instances", "note": note,
                "columns": columns + [{"title": ""}, {"title": ""}, {"title": ""}], "rows": rows, "empty": empty}

    def _snapshots_table(self, ctx: Context, inv: Inventory | None) -> dict:
        lxc = ctx.backend == "lxc"
        rows = []
        for s in (inv.snapshots if inv else []):
            values = {"name": s.instance, "snapshot": s.name, **({"project": s.project} if s.project != "default" else {})}
            restore = {"form": "restore", "title": "Restore…", "values": values, "label": f"Restore {s.instance} to {s.name}"}
            owner = cell(s.instance, f"project {s.project}" if s.project != "default" else None)
            rows.append([owner, s.name, s.created or "–", restore] if lxc else
                        [owner, s.name, s.created or "–", "yes" if s.stateful else "no", s.expires or "never", restore])
        columns = ([{"title": "Container"}, {"title": "Snapshot"}, {"title": "Taken"}] if lxc else
                   [{"title": "Instance"}, {"title": "Snapshot"}, {"title": "Taken"}, {"title": "Stateful"}, {"title": "Expires"}])
        return {"title": "Snapshots", "columns": columns + [{"title": ""}], "rows": rows,
                "empty": "No snapshots: Snapshot… beside an instance takes one." if inv is not None else "Not read."}

    @staticmethod
    def _images_table(inv: Inventory) -> dict:
        rows = [[cell(im.label, im.description or None), "virtual machine" if im.type == "virtual-machine" else "container",
                 im.architecture or "–", size(im.size), im.uploaded or "–"] for im in inv.images]
        return {"title": "Images", "columns": [{"title": "Image"}, {"title": "Type"}, {"title": "Architecture"}, {"title": "Size", "num": True},
                                               {"title": "Uploaded"}], "rows": rows, "empty": "No images: a launch fetches one."}

    @staticmethod
    def _profiles_table(inv: Inventory) -> dict:
        rows = [[cell(pr.name, pr.description or None), ", ".join(pr.devices) or "–", str(pr.used_by)] for pr in inv.profiles]
        return {"title": "Profiles", "columns": [{"title": "Profile"}, {"title": "Devices"}, {"title": "Used by", "num": True}],
                "rows": rows, "empty": "No profiles."}

    @staticmethod
    def _pools_table(inv: Inventory) -> dict:
        rows = [[cell(po.name, po.description or None), po.driver or "–", po.source or "–", po.status or "–", str(po.used_by)]
                for po in inv.pools]
        return {"title": "Storage pools", "columns": [{"title": "Pool"}, {"title": "Driver"}, {"title": "Source"}, {"title": "State"},
                                                      {"title": "Used by", "num": True}],
                "rows": rows, "empty": "No storage pool yet: incus admin init (lxd init for LXD) sets one up."}

    @staticmethod
    def _networks_table(ctx: Context, inv: Inventory) -> dict:
        managed = [n for n in inv.networks if n.managed]
        others = [n.name for n in inv.networks if not n.managed]
        rows = [[cell(n.name, n.description or None), n.type or "–", n.ipv4 or "–", n.ipv6 or "–", str(n.used_by)] for n in managed]
        return {"title": "Networks", "note": f"the machine's own interfaces, not {ctx.title}'s: {', '.join(others)}" if others else "",
                "columns": [{"title": "Network"}, {"title": "Type"}, {"title": "IPv4"}, {"title": "IPv6"}, {"title": "Used by", "num": True}],
                "rows": rows, "empty": f"No network of {ctx.title}'s own: incus admin init (lxd init) makes one."}

    @staticmethod
    def _daemons_table(ctx: Context) -> dict:
        p = ctx.probe
        units = sorted((u for u in p.units.values() if u.known and u.known.backend in (ctx.backend, "*")),
                       key=lambda u: (not u.known.daemon, not u.known.socket, u.name))
        rows = [[u.name, u.state, u.boot or "–", u.role,
                 {"form": "service", "title": "Start…", "values": {"unit": u.name, "action": "start"}, "label": f"Start {u.name}"}
                 if u.startable else ""] for u in units]
        return {"title": "Daemons", "note": f"{init_words(p)}; a service is started here only when asked, and never stopped",
                "columns": [{"title": "Service"}, {"title": "State"}, {"title": "At boot"}, {"title": "What it is"}, {"title": ""}],
                "rows": rows, "empty": f"None of {ctx.title}'s services is known to {init_words(p)} here."}

    # -- the forms (the platform's page: each change confirmed; restoring and deleting asked a second time). A form's
    # fields are its hook's arguments in order: the project, which classic LXC's forms leave out, always last ------
    def _forms(self, ctx: Context) -> list[dict]:
        lxc = ctx.backend == "lxc"
        what = "container" if lxc else "instance"
        name = {"name": "name", "label": what.capitalize(), "type": "fixed"}
        project = [] if lxc else [{"name": "project", "label": "Project", "type": "fixed", "empty": "default"}]
        stop_note = ("asks it to shut down, and stops it hard after 60 s" if lxc else
                     "a clean shutdown, waited for up to 60 s (one that does not shut down by then keeps running)")
        power = {"id": "power", "hook": "power", "title": f"Start, stop or restart a {what}",
                 "fields": [name, {"name": "action", "label": "Do", "type": "choice", "value": "start", "choices": [
                     {"value": "start", "title": "Start", "note": "boots it"},
                     {"value": "stop", "title": "Stop", "note": stop_note},
                     {"value": "restart", "title": "Restart", "note": "a stop, then a start"}]}, *project],
                 "submit": "Review",
                 "confirm": {"title": "{action} {name}?", "words": f"Asked of {ctx.title} now; nothing else changes.",
                             "yes": "Yes, do it"}}
        snapshot = {"id": "snapshot", "hook": "snapshot", "title": f"Take a snapshot of a {what}",
                    "fields": [name, *([] if lxc else [{"name": "snapshot", "label": "Its name", "type": "text",
                                                        "placeholder": "snap0, before-upgrade",
                                                        "note": "letters, digits, dots, dashes, underscores; empty: the next free name (snap0, snap1...)"}]),
                               *project],
                    "submit": "Review",
                    "confirm": {"title": "Take a snapshot of {name}?",
                                "words": ("lxc-snapshot copies the container (an overlay, btrfs or zfs one is snapshotted instead) "
                                          "and names the snapshot itself (snap0, snap1...)." if lxc else
                                          "Its disk is kept as it is now (not a running instance's memory). On a dir storage pool "
                                          "the snapshot is a full copy, and takes a while."),
                                "yes": "Take it"}}
        restore = {"id": "restore", "hook": "restore", "title": f"Restore a {what} to a snapshot",
                   "fields": [name, {"name": "snapshot", "label": "Snapshot", "type": "fixed"},
                              {"name": "accept_restore", "type": "accept", "title": "Lose what changed since the snapshot?",
                               "yes": "Restore it",
                               "words": "{name}'s disk is replaced by {snapshot}'s: whatever changed in it since that snapshot is lost "
                                        "for good. A snapshot taken first keeps it."}, *project],
                   "confirm": {"title": "Restore {name} to {snapshot}?",
                               "words": ("{name} is put back as it was in {snapshot}." + (" It must be stopped." if lxc else
                                         " A running one is stopped for it and started again.")),
                               "yes": "Restore", "danger": True}}
        delete = {"id": "delete", "hook": "delete", "title": f"Delete a {what}",
                  "fields": [name,
                             {"name": "accept_delete", "type": "accept", "title": "Delete it for good?", "yes": "Delete it for good",
                              "words": "Deleting {name} cannot be undone: its disk and every snapshot of it are gone for good."}, *project],
                  "confirm": {"title": "Delete {name}?", "words": f"{{name}} and its snapshots are removed from {ctx.title}.",
                              "yes": "Delete", "danger": True}}
        how = {"openrc": "rc-service {unit} start", "sysvinit": "service {unit} start"}.get(ctx.probe.init, "systemctl start {unit}")
        service = {"id": "service", "hook": "service", "title": "Start a service",
                   "fields": [{"name": "unit", "label": "Service", "type": "fixed"}, {"name": "action", "label": "Do", "type": "fixed", "value": "start"}],
                   "confirm": {"title": "Start {unit}?", "words": f"{how}, as root (sudo -n when the platform is not root). "
                                                                  "Whether it starts at boot is left as it is.", "yes": "Start it"}}
        wake = {"id": "wake", "hook": "wake", "title": "Read now", "fields": [],
                "confirm": {"title": f"Read {ctx.title} now?",
                            "words": (f"The {ctx.title} daemon is idle: {ctx.daemon_by or 'its socket'} listens, and connecting to it starts "
                                      "the daemon. Read now connects, and the plugin reads it from then on, until the platform lets it go."),
                            "yes": "Read now"}}
        setup = {"id": "setup_oci", "hook": "setup_oci", "title": f"Set up {svcs.OCI} for Liminal's services",
                 "fields": [{"name": "accept_download", "type": "accept", "title": "Download and install it?",
                             "yes": "Download and install",
                             "words": (f"{svcs.OCI} is made from {svcs.OCI_IMAGE.get(ctx.backend or 'incus', '')} and "
                                       f"Docker's packages are installed in it from download.docker.com: "
                                       f"{svcs.OCI_SIZES}.")}],
                 "confirm": {"title": f"Set up {svcs.OCI}?",
                             "words": (f"One system container, {svcs.OCI}, with nesting on and boot.autostart=false, "
                                       "and Docker inside it: Liminal's services run there, each on its own network. "
                                       "Nothing else on this machine changes; Delete… removes it."),
                             "yes": "Set it up"}}
        return [power, snapshot, restore, delete, service, wake, *([setup] if not lxc else [])]

    # -- the hooks: changes, each asked ---------------------------------------------------------------------------
    def _project_args(self, ctx: Context, project: str | None) -> list[str]:
        return ["--project", project] if project and ctx.backend != "lxc" else []

    def _find(self, ctx: Context, name: str, project: str | None):
        """The instance asked of (read now): refused when there is none of that name."""
        inv = self._inventory(ctx)
        if inv.problems and not inv.instances:
            raise LxdError(inv.problems[0], denied=inv.denied)
        wanted = project or (None if ctx.access.kind == "restricted" or ctx.backend == "lxc" else "default")
        found = inv.instance(name, wanted)
        if found is None:
            raise Refusal(f"no {'container' if ctx.backend == 'lxc' else 'instance'} named {name}"
                          + (f" in the project {project}" if project else "") + " here")
        return found

    def power(self, name, action, project=None) -> dict:
        """Start, stop (a clean shutdown, waited for STOP_S) or restart an instance."""
        act = str(action or "").strip().lower()
        if act not in POWER:
            raise Refusal(f"{act!r} is none of {', '.join(POWER)}")
        name, project = checked(name, "an instance's name"), project_of(project)
        ctx = self._ready()
        if ctx.backend == "lxc":
            args = {"start": ["lxc-start", "-n", name], "stop": ["lxc-stop", "-n", name, "-t", str(STOP_S)],
                    "restart": ["lxc-stop", "-n", name, "-r", "-t", str(STOP_S)]}[act]
        else:
            args = [ctx.client, act, name, *(["--timeout", str(STOP_S)] if act != "start" else []), *self._project_args(ctx, project)]
        return answer(f"{name}: {DONE[act]}", self._run(ctx, *args, timeout=TIMEOUTS[act]))

    def snapshot(self, name, snapshot=None, project=None) -> dict:
        """A snapshot of an instance taken now (named, or the next free name)."""
        name, project = checked(name, "an instance's name"), project_of(project)
        snap = checked(snapshot, "a snapshot's name") if given(snapshot) else None
        ctx = self._ready()
        if ctx.backend == "lxc":
            if snap:
                raise Refusal("classic LXC names its snapshots itself (snap0, snap1...): leave the name empty")
            args = ["lxc-snapshot", "-n", name]
        elif ctx.backend == "incus":
            args = [ctx.client, "snapshot", "create", name, *([snap] if snap else []), *self._project_args(ctx, project)]
        else:
            args = [ctx.client, "snapshot", name, *([snap] if snap else []), *self._project_args(ctx, project)]
        return answer(f"{name}: a snapshot taken" + (f" ({snap})" if snap else ""), self._run(ctx, *args, timeout=CHANGE_S))

    def restore(self, name, snapshot, accept_restore=False, project=None) -> dict:
        """An instance put back as it was in one of its snapshots: what changed since is lost, so asked twice. The
        project comes last, so that classic LXC's form (which has none) asks the same arguments in the same places."""
        name, project = checked(name, "an instance's name"), project_of(project)
        snap = checked(snapshot, "a snapshot's name")
        ctx = self._ready()
        self._guard(ctx, name, "restore")
        inst = self._find(ctx, name, project)
        if not any(s.name == snap for s in inst.snapshots):
            raise Refusal(f"{name} has no snapshot named {snap}: {', '.join(s.name for s in inst.snapshots) or 'it has none'}")
        if ctx.backend == "lxc" and inst.running:
            raise Refusal(f"{name} is {inst.state}: classic LXC restores a stopped container, so stop it first")
        if not yes(accept_restore):
            raise Refusal(f"restoring {snap} replaces {name}'s disk: what changed in it since that snapshot is lost for good",
                          accept="accept_restore")
        if ctx.backend == "lxc":
            args = ["lxc-snapshot", "-n", name, "-r", snap]
        elif ctx.backend == "incus":
            args = [ctx.client, "snapshot", "restore", name, snap, *self._project_args(ctx, project)]
        else:
            args = [ctx.client, "restore", name, snap, *self._project_args(ctx, project)]
        return answer(f"{name}: restored to {snap}", self._run(ctx, *args, timeout=CHANGE_S))

    def delete(self, name, accept_delete=False, project=None) -> dict:
        """A stopped instance deleted with its snapshots: for good, so asked twice (the project last, as restore's)."""
        name, project = checked(name, "an instance's name"), project_of(project)
        ctx = self._ready()
        self._guard(ctx, name, "delete")
        inst = self._find(ctx, name, project)
        if inst.running:
            raise Refusal(f"{name} is {inst.state}: stop it first, then delete it")
        if not yes(accept_delete):
            raise Refusal(f"deleting {name} removes its disk and its {plural(len(inst.snapshots), 'snapshot')} for good: "
                          "nothing brings it back", accept="accept_delete")
        args = ["lxc-destroy", "-n", name, "-s"] if ctx.backend == "lxc" else [ctx.client, "delete", name, *self._project_args(ctx, project)]
        return answer(f"{name}: deleted", self._run(ctx, *args, timeout=CHANGE_S))

    def service(self, unit, action="start") -> dict:
        """One of the daemon's services started (as root: sudo -n when the platform is not); none is ever stopped."""
        if str(action or "start").strip().lower() != "start":
            raise Refusal("only start: a service is started here when asked, and never stopped")
        unit = str(unit or "").strip()
        if not UNIT.match(unit):
            raise Refusal(f"{unit!r} is not a service's name")
        ctx = self._context()
        if ctx.backend is None:
            raise LxdError(install_words(ctx.probe))
        mine = {u.name: u for u in ctx.probe.units.values() if u.known and u.known.backend in (ctx.backend, "*")}
        u = mine.get(unit)
        if u is None:
            raise Refusal(f"{unit} is not one of {ctx.title}'s services here: {', '.join(sorted(mine)) or 'none is known'}")
        if u.up:
            return answer(f"{unit} is {u.state} already")
        if not u.startable:
            raise Refusal(f"{unit} is {u.state}: not started from here")
        cmd = start_command(ctx.probe.init, unit)
        try:
            out = ctx.shell.run(*cmd, timeout=SERVICE_S)
        except CommandError as e:
            if e.denied:
                raise LxdError(f"{e}; or start it yourself: sudo {' '.join(cmd)}", denied=True) from None
            raise
        return answer(f"{unit} started ({' '.join(cmd)})", out)

    def wake(self) -> dict:
        """An idle daemon read now (connecting starts it), and from then on until the platform lets the plugin go."""
        ctx = self._ready()
        self._woken = True
        inv = self._inventory(ctx)
        self._remember(ctx, inv)
        if inv.problems:
            return answer(f"read, with trouble: {inv.problems[0]}", "\n".join(inv.problems[1:]), ok=False)
        return answer(f"{ctx.title} read: {plural(len(inv.instances), 'instance')}, {sum(i.running for i in inv.instances)} running")

    def run(self, *command: str, **options) -> str:
        """The client with these arguments (incus ..., lxc ...), or one of classic LXC's lxc-* tools, its output."""
        ctx = self._ready()
        if not command:
            raise Refusal("nothing to run")
        if ctx.backend == "lxc":
            if not str(command[0]).startswith("lxc-"):
                raise Refusal("classic LXC's own tools only: lxc-ls, lxc-info, lxc-start, ...")
            return self._run(ctx, *command)
        return self._run(ctx, ctx.client, *command)


    # -- the one "run a service" interface (0.4.0, liminal-libs 1.93.0's ContainerHost) ---------------------------------
    def _guard(self, ctx: Context, name: str, what: str) -> None:
        """A service's instance is changed on its own plugin's page, and liminal-oci is not deleted or restored while
        it holds a service of Liminal's (or while that cannot be read)."""
        if name != svcs.OCI and not name.startswith("liminal-"):
            return
        try:
            ready, hosted = self._hosted_here()
        except Exception as e:  # noqa: BLE001 - not read: nothing is done to what may be a service's
            raise Refusal(f"{name} may hold Liminal's services, and they cannot be read now ({e}): nothing done") from None
        if name == svcs.OCI and not ready:
            raise Refusal(f"{svcs.OCI} may hold Liminal's services, and they cannot be read while it does not answer: "
                          f"start it first, or {what} it yourself ({ctx.client} {what} {svcs.OCI})")
        if name == svcs.OCI:
            if hosted:
                raise Refusal(f"{svcs.OCI} holds Liminal's services ({', '.join(sorted(hosted))}): remove them on their "
                              f"own pages first (their Remove… keeps their data), then {what} it")
            return
        for sid, containers in hosted.items():
            if name in containers:
                raise Refusal(f"{name} is the instance of Liminal's service {sid}: {what} it on "
                              f"{sid.split('/', 1)[0]}'s page (its Remove… keeps its volumes and says what stays)")

    def _hosted_here(self) -> tuple[bool, dict[str, set]]:
        """Whether this machine's target answers, and Liminal's services on it as its runtime reads them: {sid: its
        instances or containers}. Read now, with the services' read."""
        out: dict[str, set] = {}
        ready = False
        self._want_once = True
        for t in self.targets(fresh=True):
            if not t.ready:
                continue
            ready = True
            for r in self.runtime_of(t).hosted():
                out.setdefault(str(r.get("sid")), set()).update(str(p.get("container")) for p in r.get("parts") or [])
        return ready, out

    def _platform_lan(self) -> tuple[str, str, str, str]:
        """(stack, path, the words of a port opened to your network, whose firewall decides). The stack as every
        container plugin names it (0.4.1, liminal-libs 1.95.0's containers.stack_of, decided 2026-11-25): "wsl" inside
        a WSL distribution (every Linux there shares WSL 2's one VM; the Linux platform's firewall-linux there owns
        "wsl" and allocates from the Linux half), "linux" on a Linux machine of its own. Inside WSL a port meets your
        network through WSL's NAT, which Windows' firewall decides."""
        said = getattr(linux, "wsl", None)
        in_wsl = bool(said is not None and said())
        stack = C.stack_of(True, in_wsl)
        if in_wsl:
            return stack, "wsl-nat", WSL_LAN, "windows"
        return stack, "direct", LINUX_LAN, "linux"

    def _read_services(self, ctx: Context) -> dict:
        """The services' read (one script, with the platform's rights): the server's extensions, the default pool,
        skopeo and umoci, liminal-oci and the Docker inside it. Asked only of a daemon that runs (or was read now)."""
        try:
            return svcs.parse_services(ctx.shell.sh(svcs.services_script(ctx.client), root=ctx.access.as_root,
                                                    timeout=READ_S))
        except CommandError as e:
            return {"problem": str(e)}

    def runtime_targets(self) -> list[Target]:
        """Its one target, the software this machine drives (incus, lxd; classic LXC is not offered), read with the
        services' read only once a service plugin asked or a grant, plan or work is held: until then its state comes
        from the look alone. A look never wakes an idle daemon, nor starts a stopped one or liminal-oci."""
        wanted = self.service_reads_wanted() or self._want_once
        self._want_once = False
        self._full = wanted
        note = self.not_for_here()
        stack, path, lan_words, firewall = self._platform_lan() if not note else ("linux", "direct", "", "linux")
        base = dict(plugin=self.name, system="linux", stack=stack, path=path, lan_words=lan_words, firewall=firewall,
                    reach="127.0.0.1")
        if note:  # not for this machine at all: asked nothing
            return [Target(id="lxd", title="LXC / LXD", mechanism="lxd-docker", here=False, state="not here", why=note,
                           **base)]
        try:
            ctx = self._recent_context()
        except CommandError as e:
            return [Target(id="lxd", title="LXC / LXD", mechanism="lxd-docker", state="not answering", why=str(e), **base)]
        if ctx.backend is None:
            return [Target(id="lxd", title="LXC / LXD", mechanism="lxd-docker", state="not answering",
                           why=install_words(ctx.probe), **base)]
        soft = software(ctx.probe, ctx.backend)
        guess = "incus-oci" if ctx.backend == "incus" else "lxd-docker"
        base.update(id=ctx.backend, platform=self._platform(), version=ctx.probe.versions.get(TOOL[ctx.backend], ""))
        if ctx.backend == "lxc":
            return [Target(title=soft, mechanism="lxd-docker", state="not answering", why=LXC_WORDS, **base)]
        if ctx.access.kind in ("none", "restricted"):
            return [Target(title=soft, mechanism=guess, state="no rights", why=ctx.access.words, **base)]
        if ctx.daemon == "idle" and not self._woken:
            return [Target(title=soft, mechanism=guess, state="idle",
                           why=f"the {ctx.title} daemon is idle ({ctx.daemon_by} listens): Read now… on the LXD page reads "
                               "it, which starts it; nothing here wakes it", **base)]
        if ctx.daemon == "stopped":
            return [Target(title=soft, mechanism=guess, state="stopped",
                           why=f"the {ctx.title} daemon is stopped ({ctx.daemon_by}): Start… under Daemons on the LXD page "
                               "starts it; nothing here starts it", **base)]
        if not wanted:  # its page alone asks: the look says what it can, and no more is read
            return [Target(title=f"{soft}: its services' mechanism is read once a service plugin asks", mechanism=guess,
                           **base)]
        got = self._read_services(ctx)
        if got.get("problem"):
            return [Target(title=soft, mechanism=guess, state="not answering", why=got["problem"], **base)]
        server = got.get("server") or {}
        env = server.get("environment") or {}
        arch = svcs.ARCHES.get(str(env.get("kernel_architecture") or ""), str(env.get("kernel_architecture") or "amd64"))
        version = str(env.get("server_version") or base["version"])
        base.update(arch=arch, version=version)
        pool = str(got.get("pool") or "")
        client = [*ctx.shell.prefix(root=ctx.access.as_root), ctx.client]
        oci_ok = ctx.backend == "incus" and "instance_oci" in (server.get("api_extensions") or [])
        initial = "storage_volumes_initial_values" in (server.get("api_extensions") or [])  # 0.4.1: initial.uid
        missing = sorted({"skopeo", "umoci"} - set(got.get("tools") or ()))
        if not pool:
            return [Target(title=soft, mechanism=guess, state="not answering",
                           why=f"{ctx.title} has no storage pool in its default profile: incus admin init (lxd init) "
                               "sets one up", **base)]
        where = f"in custom volumes of {ctx.title}'s storage pool {pool} (Delete its data… or deleting the pool deletes them)"
        if oci_ok and not missing:
            self._svc_seen[ctx.backend] = {"mechanism": "incus-oci", "client": client, "pool": pool, "arch": arch,
                                           "version": version, "lan": (path, lan_words), "where": where}
            return [Target(title=f"{soft}: its own OCI instances", mechanism="incus-oci", where_data=where, **base)]
        why_not = ("LXD runs no OCI image itself" if ctx.backend == "lxd" else
                   f"this Incus lacks instance_oci (Incus 6.3 and later)" if not oci_ok else
                   f"{' and '.join(missing)} {'is' if len(missing) == 1 else 'are'} not installed for Incus' OCI images")
        title = f"{soft}: Docker inside {svcs.OCI} ({why_not})"
        oci = got.get("oci")
        if oci is None:
            return [Target(title=title, mechanism="lxd-docker", state="not answering",
                           why=f"{svcs.OCI} is not set up: Set up for services… on the LXD page makes it, once you "
                               f"approve ({why_not})", **base)]
        if str(oci.get("status") or "").lower() != "running":
            return [Target(title=title, mechanism="lxd-docker", state="stopped",
                           why=f"{svcs.OCI} is {str(oci.get('status') or 'stopped').lower()}: Start… beside it on the "
                               "LXD page starts it; nothing here starts it", **base)]
        docker = got.get("docker")
        if not isinstance(docker, dict):
            return [Target(title=title, mechanism="lxd-docker", state="not answering",
                           why=f"Docker inside {svcs.OCI} does not answer: {got.get('docker_error') or 'not read'}", **base)]
        dversion = str((docker.get("Server") or {}).get("Version") or "")
        where = f"in custom volumes of {ctx.title}'s storage pool {pool}, bound into {svcs.OCI}"
        self._svc_seen[ctx.backend] = {"mechanism": "lxd-docker", "client": client, "pool": pool, "arch": arch,
                                       "version": dversion, "lan": (path, lan_words), "where": where,
                                       "initial": initial}
        base["version"] = dversion
        return [Target(title=f"{title}, Docker {dversion}", mechanism="lxd-docker", where_data=where, **base)]

    def targets(self, fresh: bool = False) -> list[Target]:
        """The base's, read again with the services' read once that is wanted and what is kept was read without it."""
        if not fresh and not self._full and self.service_reads_wanted():
            fresh = True
        return ContainerHost.targets(self, fresh)

    def runtime_of(self, target: Target):
        """That target's mechanism: IncusRuntime (incus-oci) or OciDocker (lxd-docker), its client as the platform's
        rights run it, the service runner and the streamer."""
        seen = self._svc_seen.get(target.id)
        if target.state != "ready" or seen is None:
            raise Refusal(f"{target.id} hosts no service now: {target.why or 'read it again'}")
        kw = dict(pool=seen["pool"], arch=seen["arch"], version=seen["version"], lan=seen["lan"], where_data=seen["where"])
        if seen["mechanism"] == "incus-oci":
            return svcs.IncusRuntime(seen["client"], self._service_command, self._stream, **kw)
        return svcs.OciDocker(seen["client"], self._service_command, self._stream, initial=bool(seen.get("initial")),
                              **kw)

    def service_reads_wanted(self) -> bool:
        """Whether its page reads its services now: once a service plugin asked, a grant was made, a plan or a work is
        held, or the last read named an instance of Liminal's; otherwise its page asks nothing more than before 0.4.0."""
        if self._svc.plans.waiting() or self._svc.works.all() or self._svc.askers or self.grants():
            return True
        return bool(self._learned.get("liminal"))

    def _oci_missing(self) -> bool:
        """Whether the last services' read found Docker's way (lxd-docker) needed and liminal-oci not set up."""
        with self._svc.lock:
            kept = self._svc.targets
        return any(t.mechanism == "lxd-docker" and t.state == "not answering" and "not set up" in t.why
                   for t in (kept[1] if kept else ()))

    def _service_command(self, argv, timeout, stdin=None, env=None, binary=False, out=None, err=None):
        """0.4.5 (T37d): `err` (the library's DockerRuntime, keeping a container's log) handed on: to a service runner
        that does not take it, its errors are written there once it answered."""
        if self._service_runner is not None:
            if err is not None:
                if svcs.takes(self._service_runner, "err"):
                    return self._service_runner(argv, timeout, stdin=stdin, env=env, binary=binary, out=out, err=err)
                return svcs.errors_into(err, self._service_runner(argv, timeout, stdin=stdin, env=env, binary=binary,
                                                                  out=out))
            return self._service_runner(argv, timeout, stdin=stdin, env=env, binary=binary, out=out)
        if self._shell is not None or self._runner is not None:  # a test's stand-in: never run for real
            raise Refusal("this stand-in shell takes no service command: give a service runner")
        return svcs.service_run(argv, timeout, stdin=stdin, env=env, binary=binary, out=out, err=err)

    def _stream(self, argv, timeout, line, stop=None):
        if self._streamer is not None:
            return self._streamer(argv, timeout, line, stop)
        if self._shell is not None or self._runner is not None:
            raise Refusal("this stand-in shell streams no command: give a streamer")
        return svcs.stream(argv, timeout, line, stop)

    @staticmethod
    def _port_holders(port: int) -> list[str]:
        """Who listens on `port` of this machine, from its socket table (nothing is sent anywhere): each program in
        words; [] when none, or when the table cannot be read."""
        try:
            from liminal_libs import resources
            from liminal_libs.machines.modelserver import held_words, holders

            held = holders(int(port), resources.default_probe())
            return [held_words(int(port), held)] if held else []
        except Exception:  # noqa: BLE001 - a table that cannot be read: no holder known
            return []

    def setup_oci(self, accept_download=False, log=None) -> dict:
        """liminal-oci set up (decision 15 a), from the page alone and asked twice: one system container from the
        distribution's image, nesting on, boot.autostart=false, and Docker from Docker's own repository inside it. As a
        job, each line to `log`; its Cancel, the plugin turned off or the platform's stop end it, and what was made is
        left as it is (said: Delete… removes it). Only where Incus' own OCI instances cannot run."""
        ctx = self._ready()
        if ctx.backend not in ("incus", "lxd"):
            raise Refusal(LXC_WORDS)
        if ctx.daemon == "stopped" or (ctx.daemon == "idle" and not self._woken):
            raise Refusal(f"the {ctx.title} daemon is {ctx.daemon}: start it or read it first (nothing here does)")
        got = self._read_services(ctx)
        if got.get("problem"):
            raise LxdError(got["problem"])
        if ctx.backend == "incus" and "instance_oci" in ((got.get("server") or {}).get("api_extensions") or []) \
                and {"skopeo", "umoci"} <= set(got.get("tools") or ()):
            raise Refusal(f"this Incus runs OCI images itself: Liminal's services need no {svcs.OCI} here")
        if got.get("oci") is not None:
            raise Refusal(f"{svcs.OCI} is there already ({str(got['oci'].get('status') or '').lower()})")
        if not got.get("pool"):
            raise Refusal(f"{ctx.title} has no storage pool in its default profile: incus admin init (lxd init) sets one up")
        image = svcs.OCI_IMAGE[ctx.backend]
        if not yes(accept_download):
            raise Refusal(f"{svcs.OCI} is made from {image} and Docker's packages are downloaded into it from "
                          f"download.docker.com ({svcs.OCI_SIZES})", accept="accept_download")
        say = log if log is not None else (lambda _s: None)
        client = [*ctx.shell.prefix(root=ctx.access.as_root), ctx.client]
        stopping = self._stopping  # this setup's: a detach sets it, then gives the plugin a new one
        stop = lambda: stopping.is_set() or bool(getattr(log, "cancelled", False))  # noqa: E731
        steps = ((f"{svcs.OCI} made from {image}",
                  [*client, "launch", image, svcs.OCI, *[w for c in svcs.OCI_CONFIG for w in ("-c", c)]]),
                 (f"Docker installed inside {svcs.OCI} from download.docker.com",
                  [*client, "exec", svcs.OCI, svcs.EXEC_MODE, "--", "sh", "-c", svcs.DOCKER_INSIDE]))
        try:
            for words, argv in steps:
                if stop():
                    raise svcs.IncusFailed("asked to stop")
                code, errors = self._stream(argv, svcs.SETUP_S, say, stop)
                if code != 0:
                    raise svcs.IncusFailed((errors or f"{argv[len(client)]} failed ({code})").strip().splitlines()[-1])
                say(words)
        except (svcs.IncusFailed, Refusal) as e:
            said = (f"{svcs.OCI}'s setup stopped: {e}. What was made is left as it is: Delete… beside {svcs.OCI} "
                    "removes it")
            say(said)
            return answer(said, ok=False)
        finally:
            self.forget_targets()
        return answer(f"{svcs.OCI} is set up: Docker runs inside it for Liminal's services (boot.autostart=false)")


MACHINE = LxdPlugin()
