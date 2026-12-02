import logging
import stat

import pytest

from importer import logs


def test_log_path_uses_xdg_state(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    for state_home in ("", "relative/path"):
        monkeypatch.setenv("XDG_STATE_HOME", state_home)
        assert logs.log_path() == tmp_path / ".local/state/recipe/importer.log"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert logs.log_path() == tmp_path / "state/recipe/importer.log"


@pytest.mark.parametrize("header", [
    "Authorization: Bearer other-secret",
    "AUTHORIZATION = Basic other-secret",
    '{"authorization": "Digest user=a, response=other-secret"}',
    "[(b'Authorization', b'Bearer other-secret')]",
    "Authorization:\r\n  Bearer other-secret",
])
def test_file_redacts_token_headers_and_urls_and_drops_tracebacks(header, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    logger = logging.getLogger("importer.demo")
    signed_url = "https://media.example/video?sig=private-signature"
    with logs.file_logging(token="configured-token"):
        logger.info("token=%s target=%s", "configured-token", signed_url)
        logger.info("sent %s", header)
        try:
            raise RuntimeError("exception body must not enter the file")
        except RuntimeError:
            logger.exception("request failed", stack_info=True)
        logging.getLogger("httpx").warning("third-party transport output")
    logger.warning("after closing the log")

    text = logs.log_path().read_text()
    assert "token=[redacted] target=[url]" in text
    assert "Authorization: [redacted]" in text
    assert "request failed" in text
    for secret in ("configured-token", "other-secret", "media.example", "private-signature",
                   "exception body", "Traceback", "Stack", "third-party", "after closing"):
        assert secret not in text


def test_rotation_keeps_only_recent_bounded_private_files(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(logs, "MAX_LOG_BYTES", 4096)
    logger = logging.getLogger("importer.demo")
    with logs.file_logging(token=None):
        for index in range(20):
            logger.info("event %d %s", index, "塩" * 1000)

    log = logs.log_path()
    paths = sorted(log.parent.iterdir())
    assert paths == [log, *(log.with_suffix(f".log.{index}") for index in range(1, logs.BACKUP_COUNT + 1))]
    assert all(0 < path.stat().st_size <= logs.MAX_LOG_BYTES for path in paths)
    assert all(stat.S_IMODE(path.stat().st_mode) & 0o077 == 0 for path in paths)
    assert stat.S_IMODE(log.parent.stat().st_mode) & 0o077 == 0
    assert "event 19" in log.read_text()
    assert all("event 0 " not in path.read_text() for path in paths)



def test_an_unusable_log_directory_runs_the_block_without_a_log(monkeypatch, tmp_path, capsys):
    (tmp_path / "state").write_text("a file, not a directory")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    ran = False
    with logs.file_logging(token="configured-token"):
        logging.getLogger("importer.demo").info("event")
        ran = True
    assert ran
    assert capsys.readouterr().err == (
        f"recipe: warning: cannot write the log {logs.log_path()} (Not a directory); continuing without it.\n"
    )
    assert logging.getLogger("importer").handlers == []


def test_without_a_home_directory_the_block_runs_without_a_log(monkeypatch, capsys):
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)

    def no_home():
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(logs.Path, "home", no_home)
    with logs.file_logging(token=None):
        logging.getLogger("importer.demo").info("event")
    assert capsys.readouterr().err == "recipe: warning: cannot write the log (RuntimeError); continuing without it.\n"


def test_write_errors_warn_once_without_tracebacks(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    logs.log_path().parent.mkdir(parents=True)
    logs.log_path().mkdir()  # the log file's name is taken by a directory
    with logs.file_logging(token=None):
        for index in range(3):
            logging.getLogger("importer.demo").info("event %d", index)
    err = capsys.readouterr().err
    assert err == f"recipe: warning: cannot write the log {logs.log_path()} (Is a directory); continuing without it.\n"
