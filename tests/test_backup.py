"""deployment/backup.sh with a fake docker on PATH: no real container, daemon or Mealie data.

The script runs under dash when it is installed (the HomeLab's /bin/sh), otherwise under `sh`. dash runs no EXIT trap
when a signal ends the script; bash, even as `sh`, does, so only the dash runs prove the signal traps. The test ids
name the shell that ran.

The fake keeps each service's state in a file. Like the daemon, it finishes a stop by itself after a delay, also when
the `docker compose stop` that asked for it is killed, and `start` does nothing to a container that is still
stopping. One-shot pauses (`block`) hold the run in the stop, the copy, the restart or the health check until the test
signals it.
While paused in `docker compose`, the fake acts like Compose: it handles TERM and INT even when its caller ignores
them, and exits with 128 + the signal number.
"""

import fcntl
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deployment" / "backup.sh"
SHELL = shutil.which("dash") or "sh"
TOOLS = ("sh", "flock", "setsid", "timeout", "tar", "gzip", "seq", "du")
BOTH = {"mealie": "running", "inbox": "running"}
STOPPED = {"mealie": "stopped", "inbox": "stopped"}
# The completion line as other tooling parses it.
COMPLETION = re.compile(
    r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ) backup (mealie-\d{8}T\d{6}Z\.tar\.gz) \d+ KiB; kept (\d+)((?:; \w+ \w+)*)"
)

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or any(shutil.which(tool) is None for tool in TOOLS),
    reason="needs Linux with util-linux flock and setsid, coreutils timeout, tar and gzip",
)

FAKE_DOCKER = r"""#!/bin/sh
# Stand-in for the Docker CLI and daemon. State: $FAKE_DOCKER/state/<service> = running | stopping | stopped.
F=$FAKE_DOCKER
echo "$*" >>"$F/calls"
if [ -e "$F/down" ]; then
    echo "Cannot connect to the Docker daemon" >&2
    exit 1
fi
. "$F/lib.sh"
case $1 in
    version) exit 0 ;;
    inspect)
        block health plain
        [ "$(state "${4#cid-}")" = running ] || exit 1
        if [ -e "$F/unhealthy-${4#cid-}" ]; then echo unhealthy; else echo healthy; fi
        exit 0
        ;;
    compose) ;;
    *) exit 2 ;;
esac
shift
[ "$1" = --env-file ] && shift 2
command=$1
shift
case $command in
    ps)
        if [ "$1" = --status ]; then
            # A container that is still stopping is running.
            for s in mealie inbox; do [ "$(state "$s")" = stopped ] || echo "$s"; done
        else
            [ ! -e "$F/fail-ps" ] || exit 1
            echo "cid-$2"
        fi
        ;;
    stop)
        for s do
            if [ "$(state "$s")" = running ]; then
                put "$s" stopping
                # The daemon finishes the stop even if this client is killed.
                setsid sh -c 'F=$1; . "$F/lib.sh"; sleep "$2"; put "$3" stopped' sh "$F" "$FAKE_STOP_DELAY" "$s" \
                    </dev/null >/dev/null 2>&1 8<&- 9<&- &
            fi
        done
        block stop compose
        if [ -e "$F/exit-stop" ]; then
            # One-shot: Compose got a signal on its own and exits with 128 + its number.
            code=$(cat "$F/exit-stop")
            rm -f "$F/exit-stop"
            exit "$code"
        fi
        # Like Compose, return once the daemon has finished the stop (also one that another client asked for).
        for s do
            while [ "$(state "$s")" = stopping ]; do sleep 0.02; done
        done
        ;;
    start)
        block start compose
        for s do
            # Docker leaves a container that is still stopping alone: it is running.
            [ "$(state "$s")" != stopped ] || put "$s" running
        done
        ;;
    *) exit 2 ;;
esac
"""

FAKE_LIB = r"""
state() { cat "$F/state/$1"; }
put() { echo "$2" >"$F/state/$1.$$" && mv -f "$F/state/$1.$$" "$F/state/$1"; }
# One-shot pause at phase $1 until the test creates go-$1 (or a signal ends it); $2 is the waiter's mode.
block() {
    if [ -e "$F/block-$1" ]; then
        rm -f "$F/block-$1"
        : >"$F/at-$1"
        "$FAKE_PYTHON" -I "$F/wait.py" "$F/go-$1" "$2" || exit
    fi
}
"""

FAKE_TAR = r"""#!/bin/sh
# The real tar, after noting any service that is not stopped during the copy; may pause or fail.
F=$FAKE_DOCKER
. "$F/lib.sh"
echo "tar" >>"$F/calls"
for s in mealie inbox; do
    [ "$(state "$s")" = stopped ] || echo "$s $(state "$s")" >>"$F/violations"
done
"{tar}" "$@" || exit
block copy plain
[ ! -e "$F/fail-tar" ] || exit 2
"""

WAITER = r"""
# Waits up to 30 s for the file argv[1]. Mode "compose": like Compose, handles TERM and INT even if they were ignored,
# and exits with 128 + the signal number. Mode "plain": keeps the signal dispositions it inherited, like tar.
import os, signal, sys, time

if sys.argv[2] == "compose":
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda received, frame: os._exit(128 + received))
deadline = time.monotonic() + 30
while not os.path.exists(sys.argv[1]) and time.monotonic() < deadline:
    time.sleep(0.02)
"""

WRAPPER = r"""#!/bin/sh
# A wrapper: holds its own lock on descriptor 9 and runs the backup in the foreground.
exec 9>>"$1"
flock 9
shift
"$@"
"""


def signal_group(process: subprocess.Popen, sig: int) -> None:
    """Signal the process group of a run this test started in a session of its own (`Rig.start`), and nothing else.

    The run must not have been reaped (until then its pid, and so its group's id, cannot be reused) and must lead its
    own session and group.
    """
    assert process.poll() is None, "the run has already ended"
    pid = process.pid
    assert pid > 1 and os.getsid(pid) == pid and os.getpgid(pid) == pid, f"{pid} does not lead its own group"
    os.killpg(pid, sig)


def wait_for(predicate, timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting")
        time.sleep(0.02)


class Rig:
    """~/recipe-mealie with synthetic data, the fake docker and tar on PATH, and the script's environment."""

    def __init__(self, tmp_path: Path, shell: str):
        base = tmp_path.resolve()
        self.shell = shell
        self.dir = base / "recipe-mealie"
        self.dest = base / "recipe-mealie-backups"
        self.marker = self.dest / ".restart-needed"
        self.fake = base / "docker"
        self.bin = base / "bin"
        for path in (self.dir / "data", self.dir / "inbox" / "data", self.fake / "state", self.bin):
            path.mkdir(parents=True)
        (self.dir / "data" / "mealie.db").write_bytes(b"synthetic mealie database")
        (self.dir / "inbox" / "data" / "inbox.db").write_bytes(b"synthetic inbox database")
        (self.dir / "compose.yaml").write_text("services: {}\n")
        (self.dir / ".env").write_text("SYNTHETIC=1\n")
        (self.fake / "lib.sh").write_text(FAKE_LIB)
        (self.fake / "wait.py").write_text(WAITER)
        (self.fake / "calls").touch()
        self.tool("docker", FAKE_DOCKER)
        self.tool("tar", FAKE_TAR.replace("{tar}", shutil.which("tar")))
        self.set_states(BOTH)
        self.env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(base),
            "FAKE_DOCKER": str(self.fake),
            "FAKE_STOP_DELAY": "0.5",
            "FAKE_PYTHON": sys.executable,
        }

    def tool(self, name: str, body: str) -> Path:
        path = self.bin / name
        path.write_text(body)
        path.chmod(0o755)
        return path

    def set_states(self, states: dict[str, str]) -> None:
        for service, value in states.items():
            (self.fake / "state" / service).write_text(f"{value}\n")

    def states(self) -> dict[str, str]:
        return {s: (self.fake / "state" / s).read_text().strip() for s in ("mealie", "inbox")}

    def settle(self) -> dict[str, str]:
        """The states once every stop the fake daemon was still finishing has finished."""
        wait_for(lambda: "stopping" not in self.states().values())
        return self.states()

    def calls(self) -> list[str]:
        return (self.fake / "calls").read_text().splitlines()

    def violations(self) -> str:
        path = self.fake / "violations"
        return path.read_text() if path.exists() else ""

    def block(self, phase: str) -> None:
        for leftover in (f"at-{phase}", f"go-{phase}"):
            (self.fake / leftover).unlink(missing_ok=True)
        (self.fake / f"block-{phase}").touch()

    def reached(self, phase: str) -> None:
        wait_for((self.fake / f"at-{phase}").exists)

    def release(self, phase: str) -> None:
        (self.fake / f"go-{phase}").touch()

    def archives(self) -> list[str]:
        return sorted(p.name for p in self.dest.glob("mealie-*")) if self.dest.exists() else []

    def command(self, *args: str) -> list[str]:
        return [self.shell, str(SCRIPT), *args]

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            self.command(*args), env={**self.env, **env}, capture_output=True, text=True, timeout=120, check=False
        )

    def start(self, *args: str, **env: str) -> subprocess.Popen:
        """Run in its own process group, as cron runs a job: a signal to the group reaches every process in it."""
        return subprocess.Popen(
            self.command(*args),
            env={**self.env, **env},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )


@pytest.fixture(params=[SHELL], ids=[os.path.basename(SHELL)])
def rig(request, tmp_path):
    return Rig(tmp_path, request.param)


def completion(stdout: str) -> re.Match:
    last = stdout.splitlines()[-1]
    match = COMPLETION.fullmatch(last)
    assert match, last
    return match


def assert_normal_night(rig: Rig, result: subprocess.CompletedProcess) -> None:
    assert result.returncode == 0, result.stderr
    assert completion(result.stdout)[4] == "; mealie healthy; inbox healthy"
    assert rig.settle() == BOTH
    assert not rig.marker.exists()
    assert rig.violations() == ""


def test_normal_night_is_unchanged(rig):
    result = rig.run()

    assert_normal_night(rig, result)
    assert result.stderr == ""
    assert result.stdout.count("\n") == 1
    name = completion(result.stdout)[2]
    assert rig.archives() == [name]
    archive = rig.dest / name
    assert archive.stat().st_mode & 0o777 == 0o600
    assert rig.dest.stat().st_mode & 0o777 == 0o700
    with tarfile.open(archive) as tar:
        assert set(tar.getnames()) >= {"data/mealie.db", "inbox/data/inbox.db", "compose.yaml", ".env"}
    # The same Docker commands, in the same order, as the released script.
    assert rig.calls() == [
        "compose --env-file .env ps --status running --services",
        "compose --env-file .env stop mealie inbox",
        "tar",
        "compose --env-file .env start mealie inbox",
        "compose --env-file .env ps -q mealie",
        "inspect -f {{.State.Health.Status}} cid-mealie",
        "compose --env-file .env ps -q inbox",
        "inspect -f {{.State.Health.Status}} cid-inbox",
    ]


def test_keeps_the_newest_archives(rig):
    rig.dest.mkdir(mode=0o700)
    for day in (1, 2, 3):
        (rig.dest / f"mealie-202001{day:02d}T031700Z.tar.gz").write_bytes(b"old")

    result = rig.run(MEALIE_BACKUP_KEEP="2")

    assert completion(result.stdout)[3] == "2"
    assert rig.archives() == ["mealie-20200103T031700Z.tar.gz", completion(result.stdout)[2]]


SIGNALS = [signal.SIGTERM, signal.SIGHUP, signal.SIGINT]


@pytest.mark.parametrize("phase", ["stop", "copy", "start"])
@pytest.mark.parametrize("sig", SIGNALS, ids=[s.name for s in SIGNALS])
def test_signal_to_the_job_starts_what_it_stopped(rig, sig, phase):
    rig.block(phase)
    process = rig.start()
    rig.reached(phase)

    signal_group(process, sig)
    if phase == "start":
        # The restart runs in a session of its own: the signal does not reach it, and the run waits for it.
        time.sleep(0.3)
        assert process.poll() is None
        rig.release("start")
    _, stderr = process.communicate(timeout=60)

    # After the stop, Docker would finish an interrupted stop after the start: the restart waits for it.
    assert rig.settle() == BOTH
    assert not rig.marker.exists()
    assert process.returncode == 128 + sig
    assert f"ended by {sig.name.removeprefix('SIG')}; started mealie inbox again" in stderr
    archives = rig.archives()
    assert not any(name.endswith(".partial") for name in archives)
    assert len(archives) == (1 if phase == "start" else 0)  # published just before the restart
    assert rig.violations() == ""


SECOND = [signal.SIGTERM, signal.SIGINT]


@pytest.mark.parametrize("second", SECOND, ids=[s.name for s in SECOND])
def test_a_second_signal_does_not_cut_the_restart_short(rig, second):
    """Compose handles TERM and INT although the shell ignores them while it restarts the services."""
    rig.block("copy")
    rig.block("start")
    process = rig.start()
    rig.reached("copy")
    signal_group(process, signal.SIGTERM)
    rig.reached("start")  # the restart after the first signal

    signal_group(process, second)
    time.sleep(0.3)
    rig.release("start")
    _, stderr = process.communicate(timeout=60)

    assert rig.settle() == BOTH
    assert not rig.marker.exists()
    assert process.returncode == 143
    assert "ended by TERM; started mealie inbox again" in stderr


def test_term_to_the_script_alone_ends_after_the_copy_and_restarts(rig):
    """A wrapper may signal only its child: the shell runs the trap once the copy in the foreground ends."""
    rig.block("copy")
    process = rig.start()
    rig.reached("copy")

    process.send_signal(signal.SIGTERM)
    time.sleep(0.3)
    assert process.poll() is None
    rig.release("copy")
    _, stderr = process.communicate(timeout=60)

    assert rig.settle() == BOTH
    assert not rig.marker.exists()
    assert process.returncode == 143
    assert "ended by TERM; started mealie inbox again" in stderr
    assert rig.archives() == []


@pytest.mark.parametrize("code, name", [(130, "INT"), (143, "TERM"), (129, "HUP")])
def test_compose_ended_by_a_signal_is_logged_as_that_signal(rig, code, name):
    (rig.fake / "exit-stop").write_text(str(code))

    result = rig.run()

    assert rig.settle() == BOTH
    assert not rig.marker.exists()
    assert result.returncode == code
    assert f"ended by {name}; started mealie inbox again" in result.stderr


def test_failed_copy_restarts_and_reports(rig):
    (rig.fake / "fail-tar").touch()

    result = rig.run()

    assert result.returncode == 2
    assert "ended by an error (exit status 2); started mealie inbox again" in result.stderr
    assert "KiB; kept" not in result.stdout
    assert rig.settle() == BOTH
    assert not rig.marker.exists()
    assert rig.archives() == []


def after_the_copy(sig_or_error: str, name: str) -> str:
    return f" backup: error: ended by {sig_or_error} after the copy; {name} is complete; started mealie inbox again, health not reported"


@pytest.mark.parametrize("sig", SIGNALS, ids=[s.name for s in SIGNALS])
def test_signal_after_the_restart_ends_with_one_line(rig, sig):
    """The archive is complete and the services run: nothing starts again, and one line replaces the completion line."""
    rig.block("health")
    process = rig.start()
    rig.reached("health")

    signal_group(process, sig)
    stdout, stderr = process.communicate(timeout=60)

    assert process.returncode == 128 + sig
    assert stdout == ""
    [name] = rig.archives()
    *before, last = stderr.splitlines()
    assert last == last[:20] + after_the_copy(sig.name.removeprefix("SIG"), name)
    assert before in ([], ["Terminated"], ["Hangup"])  # dash reports the health check the signal killed
    assert rig.settle() == BOTH
    assert not rig.marker.exists()
    assert rig.calls()[-2:] == ["compose --env-file .env ps -q mealie", "inspect -f {{.State.Health.Status}} cid-mealie"]
    assert rig.calls().count("compose --env-file .env start mealie inbox") == 1


def test_term_to_the_script_alone_after_the_restart_ends_with_one_line(rig):
    """A wrapper may signal only its child: the shell runs the trap once the health check in the foreground ends."""
    rig.block("health")
    process = rig.start()
    rig.reached("health")

    process.send_signal(signal.SIGTERM)
    time.sleep(0.3)
    assert process.poll() is None
    rig.release("health")
    stdout, stderr = process.communicate(timeout=60)

    assert process.returncode == 143
    assert stdout == ""
    [name] = rig.archives()
    assert stderr.splitlines() == [stderr[:20] + after_the_copy("TERM", name)]
    assert rig.settle() == BOTH
    assert "inspect -f {{.State.Health.Status}} cid-inbox" not in rig.calls()


def test_error_after_the_restart_ends_with_one_line(rig):
    (rig.fake / "fail-ps").touch()

    result = rig.run()

    assert result.returncode == 1
    assert result.stdout == ""
    [name] = rig.archives()
    assert result.stderr.splitlines() == [result.stderr[:20] + after_the_copy("an error (exit status 1)", name)]
    assert rig.settle() == BOTH
    assert not rig.marker.exists()


def test_unhealthy_service_ends_with_the_completion_line_only(rig):
    rig.tool("sleep", "#!/bin/sh\nexit 0\n")  # the health check's 24 polls without their 5 s pauses
    (rig.fake / "unhealthy-inbox").touch()

    result = rig.run()

    assert result.returncode == 1
    assert result.stderr == ""
    assert result.stdout.count("\n") == 1
    assert completion(result.stdout)[4] == "; mealie healthy; inbox unhealthy"
    assert rig.settle() == BOTH
    assert not rig.marker.exists()


@pytest.mark.parametrize("phase", ["stop", "copy", "start"])
def test_kill_leaves_the_marker_for_recover(rig, phase):
    rig.block(phase)
    process = rig.start()
    rig.reached(phase)

    signal_group(process, signal.SIGKILL)
    process.wait(timeout=60)

    if phase == "start":
        # The start runs in a session of its own and completes; the marker stays, and --recover restarts both: Docker
        # shows a container it is still stopping as running.
        rig.release("start")
        wait_for(lambda: rig.states() == BOTH)
    else:
        assert rig.settle() == STOPPED
    assert rig.marker.read_text() == "mealie\ninbox\n"
    assert rig.marker.stat().st_mode & 0o777 == 0o600

    result = rig.run("--recover")

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert result.stdout.splitlines() == [
        result.stdout[:20]
        + " backup: recovered: started mealie inbox, which an interrupted backup had left stopped"
        " (mealie healthy; inbox healthy)"
    ]
    assert rig.settle() == BOTH
    assert not rig.marker.exists()


STOP_BOTH = "compose --env-file .env stop mealie inbox"


@pytest.mark.parametrize("cut", ["backup", "restart"])
def test_recover_right_after_a_kill_waits_for_the_stop_to_end(rig, cut):
    """Docker finishes a stop that the killed run asked for; --recover starts the services only after it."""
    rig.block("stop")
    process = rig.start(FAKE_STOP_DELAY="3")
    rig.reached("stop")
    if cut == "restart":
        signal_group(process, signal.SIGTERM)
        # The restart's stop runs in a session of its own and waits for Docker.
        wait_for(lambda: rig.calls().count(STOP_BOTH) == 2)
    signal_group(process, signal.SIGKILL)
    process.wait(timeout=60)
    assert rig.states() == {"mealie": "stopping", "inbox": "stopping"}
    assert rig.marker.read_text() == "mealie\ninbox\n"

    result = rig.run("--recover")

    assert result.returncode == 0, result.stderr
    assert "recovered: started mealie inbox" in result.stdout
    assert rig.settle() == BOTH
    assert not rig.marker.exists()
    recover = rig.calls()[rig.calls().index("version") :]
    assert recover[1:3] == [STOP_BOTH, "compose --env-file .env start mealie inbox"]


def test_next_backup_starts_what_a_killed_run_left_stopped(rig):
    rig.block("copy")
    process = rig.start()
    rig.reached("copy")
    signal_group(process, signal.SIGKILL)
    process.wait(timeout=60)
    rig.settle()
    partial = [name for name in rig.archives() if name.endswith(".partial")]
    assert len(partial) == 1

    result = rig.run()

    assert_normal_night(rig, result)
    first = result.stdout.splitlines()[0]
    assert first.endswith(" backup: an earlier backup left mealie inbox stopped; this run starts them again after the copy")
    assert rig.archives() == [completion(result.stdout)[2]]  # the partial one is gone


def test_shutdown_during_the_copy_is_recovered_after_the_boot(rig):
    rig.block("copy")
    process = rig.start()
    rig.reached("copy")
    (rig.fake / "down").touch()  # the Docker daemon stops; cron does not signal the job
    rig.release("copy")
    _, stderr = process.communicate(timeout=60)

    assert process.returncode == 1
    assert "may not run again" in stderr and "keeps them for backup.sh --recover" in stderr
    assert rig.states() == STOPPED
    assert rig.marker.read_text() == "mealie\ninbox\n"

    (rig.fake / "down").unlink()  # the boot
    result = rig.run("--recover")

    assert result.returncode == 0, result.stderr
    assert rig.settle() == BOTH
    assert not rig.marker.exists()


def test_recover_without_marker_does_nothing(rig):
    result = rig.run("--recover")

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert rig.calls() == []


def test_recover_waits_for_docker_then_reports(rig):
    rig.dest.mkdir(mode=0o700)
    rig.marker.write_text("mealie\ninbox\n")
    rig.set_states(STOPPED)
    (rig.fake / "down").touch()

    began = time.monotonic()
    result = rig.run("--recover", MEALIE_BACKUP_WAIT="3")
    took = time.monotonic() - began

    assert result.returncode == 1
    assert "--recover: Docker did not answer within 3 s; mealie inbox stay stopped" in result.stderr
    assert 2 <= took < 30  # whole seconds: at least WAIT - 1
    assert rig.marker.exists()
    assert rig.states() == STOPPED


def test_recover_starts_once_docker_answers(rig):
    rig.dest.mkdir(mode=0o700)
    rig.marker.write_text("mealie\ninbox\n")
    rig.set_states(STOPPED)
    (rig.fake / "down").touch()

    process = rig.start("--recover", MEALIE_BACKUP_WAIT="60")
    time.sleep(1)
    assert process.poll() is None
    (rig.fake / "down").unlink()
    stdout, stderr = process.communicate(timeout=60)

    assert process.returncode == 0, stderr
    assert "recovered: started mealie inbox" in stdout
    assert rig.settle() == BOTH
    assert not rig.marker.exists()


def test_recover_leaves_a_running_backup_alone(rig):
    rig.block("copy")
    process = rig.start()
    rig.reached("copy")

    result = rig.run("--recover")

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert rig.states() == STOPPED
    rig.release("copy")
    stdout, stderr = process.communicate(timeout=60)
    assert process.returncode == 0, stderr
    assert completion(stdout)[4] == "; mealie healthy; inbox healthy"
    assert rig.violations() == ""


def test_two_runs_at_once_run_one_after_the_other(rig):
    rig.block("copy")
    first = rig.start()
    rig.reached("copy")
    second = rig.start()
    time.sleep(1.2)
    assert second.poll() is None
    assert rig.calls().count("compose --env-file .env ps --status running --services") == 1

    rig.release("copy")
    out1, err1 = first.communicate(timeout=60)
    out2, err2 = second.communicate(timeout=60)

    assert (first.returncode, second.returncode) == (0, 0), err1 + err2
    names = [completion(out1)[2], completion(out2)[2]]
    assert names[0] != names[1]
    assert rig.archives() == sorted(names)
    assert rig.settle() == BOTH
    assert not rig.marker.exists()
    assert rig.violations() == ""


def test_waits_for_another_run_only_so_long(rig):
    lock = os.open(rig.dir, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = rig.run(MEALIE_BACKUP_WAIT="1")
    finally:
        os.close(lock)

    assert result.returncode == 75
    assert "another backup.sh run still holds" in result.stderr
    assert rig.calls() == []
    assert rig.states() == BOTH


def test_service_stopped_before_the_backup_stays_stopped(rig):
    rig.set_states({"inbox": "stopped"})

    result = rig.run()

    assert result.returncode == 0, result.stderr
    assert completion(result.stdout)[4] == "; mealie healthy"
    assert "compose --env-file .env start mealie" in rig.calls()
    assert rig.settle() == {"mealie": "running", "inbox": "stopped"}
    assert not rig.marker.exists()


def test_service_stopped_before_an_interrupted_backup_stays_stopped(rig):
    rig.set_states({"inbox": "stopped"})
    rig.block("copy")
    process = rig.start()
    rig.reached("copy")
    signal_group(process, signal.SIGKILL)
    process.wait(timeout=60)
    rig.settle()
    assert rig.marker.read_text() == "mealie\n"

    assert rig.run("--recover").returncode == 0
    assert rig.settle() == {"mealie": "running", "inbox": "stopped"}

    rig.block("copy")
    process = rig.start()
    rig.reached("copy")
    signal_group(process, signal.SIGTERM)
    _, stderr = process.communicate(timeout=60)
    assert "started mealie again" in stderr
    assert rig.settle() == {"mealie": "running", "inbox": "stopped"}


def test_keeps_a_wrapper_lock_when_the_wrapper_is_killed(rig):
    """A wrapper holds its lock on descriptor 9; the backup inherits it and must keep it open until it ends."""
    wrapper = rig.tool("wrapper", WRAPPER)
    lock_file = rig.fake / "wrapper.lock"
    log = rig.fake / "backup.log"
    rig.block("copy")
    with log.open("w") as out:
        process = subprocess.Popen(
            ["sh", str(wrapper), str(lock_file), rig.shell, str(SCRIPT)],
            env=rig.env,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    rig.reached("copy")

    process.kill()  # the wrapper alone
    process.wait(timeout=60)

    def locked() -> bool:
        fd = os.open(lock_file, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(fd)
        return False

    assert locked()
    rig.release("copy")
    wait_for(lambda: not locked())
    wait_for(lambda: "KiB; kept" in log.read_text())
    assert completion(log.read_text())[4] == "; mealie healthy; inbox healthy"
    assert rig.settle() == BOTH


def test_rejects_unknown_arguments(rig):
    result = rig.run("--recovr")

    assert result.returncode == 2
    assert "usage: backup.sh [--recover]" in result.stderr
    assert rig.calls() == []
