import ssl
from pathlib import Path

import certifi
import pytest

from importer.config import (
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OLLAMA_URL,
    DEFAULT_RETENTION_DAYS,
    Config,
    ConfigError,
    load_config,
)

TOKEN = "file-token-0123456789"


@pytest.fixture
def env(tmp_path):
    """An environment isolated from the real user: XDG directories point into tmp_path."""
    return {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
    }


def write_env_file(env, text):
    path = Path(env["XDG_CONFIG_HOME"]) / "recipe" / "importer.env"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_defaults_without_environment_or_file(env, tmp_path):
    config = load_config(env)
    assert config.mealie_url is None
    assert config.mealie_token is None
    assert config.inbox_url is None and config.inbox_token is None
    assert config.ollama_start == config.ollama_stop == ()
    assert config.ollama_url == DEFAULT_OLLAMA_URL
    assert config.ollama_model == DEFAULT_OLLAMA_MODEL
    assert config.work_root == tmp_path / "cache" / "recipe"
    assert config.env_file == tmp_path / "config" / "recipe" / "importer.env"
    assert config.whisper_model_dir == tmp_path / "data" / "recipe" / "models"
    assert config.retention_days == DEFAULT_RETENTION_DAYS == 7
    # Today's limits (PROJECT.md §12), which are also the highest allowed.
    assert (config.max_video_minutes, config.max_download_mb, config.max_frames, config.max_temp_disk_mb) == (
        60, 512, 60, 2048
    )
    assert config.max_step_images == 10


def test_inbox_settings_and_argument_quoting(env):
    env.update(
        RECIPE_INBOX_URL="https://inbox.example:9926/",
        RECIPE_INBOX_TOKEN=TOKEN,
        RECIPE_OLLAMA_START='launch "an argument" $LITERAL',
        RECIPE_OLLAMA_STOP="stop --user",
    )
    config = load_config(env)
    assert config.inbox_url == "https://inbox.example:9926"
    assert config.inbox_token == TOKEN and TOKEN not in repr(config)
    assert config.ollama_start == ("launch", "an argument", "$LITERAL")
    assert config.ollama_stop == ("stop", "--user")


@pytest.mark.parametrize("key,value", [
    ("RECIPE_INBOX_URL", "ftp://inbox.example"),
    ("RECIPE_INBOX_URL", "http://inbox.example/?sensitive"),
    ("RECIPE_INBOX_URL", "http://user:password@inbox.example"),
    ("RECIPE_INBOX_TOKEN", "invalid private token"),
    ("RECIPE_OLLAMA_START", "launch 'unterminated"),
])
def test_invalid_inbox_settings_do_not_echo_values(env, key, value):
    env[key] = value
    with pytest.raises(ConfigError, match=key) as error:
        load_config(env)
    assert value not in str(error.value)


def test_env_file_is_read(env):
    write_env_file(
        env,
        "# comment\n"
        "\n"
        "RECIPE_MEALIE_URL=http://mealie.example:9925/\n"
        f'export RECIPE_MEALIE_TOKEN="{TOKEN}"\n'
        "RECIPE_OLLAMA_MODEL = 'some-model:1b'\n"
        "RECIPE_WORK_ROOT=/var/tmp/recipe-work\n"
        "RECIPE_RETENTION_DAYS=30\n"
        "UNRELATED_KEY=ignored\n",
    )
    config = load_config(env)
    assert config.mealie_url == "http://mealie.example:9925"
    assert config.mealie_token == TOKEN
    assert config.ollama_model == "some-model:1b"
    assert config.work_root == Path("/var/tmp/recipe-work")
    assert config.retention_days == 30


def test_environment_overrides_env_file(env):
    write_env_file(
        env,
        f"RECIPE_MEALIE_URL=http://from-file:9925\nRECIPE_MEALIE_TOKEN={TOKEN}\nRECIPE_OLLAMA_MODEL=file-model\n",
    )
    env |= {"RECIPE_MEALIE_TOKEN": "env-token", "RECIPE_OLLAMA_MODEL": "env-model"}
    config = load_config(env)
    assert config.mealie_token == "env-token"
    assert config.ollama_model == "env-model"
    assert config.mealie_url == "http://from-file:9925"  # not set in the environment: the file still applies


def test_empty_environment_value_falls_back_to_file(env):
    write_env_file(env, f"RECIPE_MEALIE_TOKEN={TOKEN}\n")
    env["RECIPE_MEALIE_TOKEN"] = "  "
    assert load_config(env).mealie_token == TOKEN


def test_explicit_env_file(env, tmp_path):
    other = tmp_path / "other.env"
    other.write_text("RECIPE_OLLAMA_MODEL=other-model\n", encoding="utf-8")
    write_env_file(env, "RECIPE_OLLAMA_MODEL=default-file-model\n")
    env["RECIPE_ENV_FILE"] = str(other)
    config = load_config(env)
    assert config.ollama_model == "other-model"
    assert config.env_file == other


def test_explicit_env_file_must_exist(env, tmp_path):
    env["RECIPE_ENV_FILE"] = str(tmp_path / "missing.env")
    with pytest.raises(ConfigError, match="RECIPE_ENV_FILE: env file not found") as exc:
        load_config(env)
    assert env["RECIPE_ENV_FILE"] not in str(exc.value)


def test_unreadable_explicit_env_file_does_not_echo_path(env, tmp_path):
    env["RECIPE_ENV_FILE"] = str(tmp_path)
    with pytest.raises(ConfigError, match="RECIPE_ENV_FILE: cannot read env file") as exc:
        load_config(env)
    assert env["RECIPE_ENV_FILE"] not in str(exc.value)


def test_missing_token_is_reported_by_require(env):
    write_env_file(env, "RECIPE_MEALIE_URL=http://mealie.example:9925\nRECIPE_MEALIE_TOKEN=\n")
    config = load_config(env)  # loading works without a token; only commands that need Mealie fail
    assert config.mealie_token is None
    with pytest.raises(ConfigError) as exc:
        config.require("mealie_url", "mealie_token")
    message = str(exc.value)
    assert "RECIPE_MEALIE_TOKEN" in message
    assert "RECIPE_MEALIE_URL" not in message
    assert str(config.env_file) not in message


def test_require_passes_when_set(env):
    env |= {"RECIPE_MEALIE_URL": "https://mealie.example", "RECIPE_MEALIE_TOKEN": TOKEN}
    load_config(env).require("mealie_url", "mealie_token")


def test_token_is_not_in_repr(env):
    env["RECIPE_MEALIE_TOKEN"] = TOKEN
    config = load_config(env)
    assert TOKEN not in repr(config)
    assert TOKEN not in str(config)


def test_malformed_line_error_does_not_echo_the_line(env):
    path = write_env_file(env, f"RECIPE_MEALIE_URL=http://mealie.example\n{TOKEN}\n")
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    assert str(exc.value) == "XDG_CONFIG_HOME: env file line 2: expected KEY=VALUE"
    assert str(path) not in str(exc.value)
    assert TOKEN not in str(exc.value)


@pytest.mark.parametrize(
    "url",
    [
        "mealie.example:9925",
        "ftp://mealie.example",
        "https:///no-host",
        "http://[::1",
        "http://:9925",
        "http://host:notaport",
        "http://host:99999",
        "http://user:secret@",
        "http://user:secret@host",
        "http://@host",
        "http://invalid host",
        "http://host\0",
    ],
)
@pytest.mark.parametrize("var", ["RECIPE_MEALIE_URL", "RECIPE_OLLAMA_URL"])
@pytest.mark.parametrize("from_file", [False, True], ids=["environment", "env-file"])
def test_invalid_url_is_rejected_without_echoing_it(env, var, url, from_file):
    if from_file:
        write_env_file(env, f"{var}={url}\n")
    else:
        env[var] = url
    with pytest.raises(ConfigError, match=var) as exc:
        load_config(env)
    assert url not in str(exc.value)
    assert "secret" not in str(exc.value)


def test_ca_file_unset_keeps_the_built_in_trust_list(env):
    config = load_config(env)
    assert config.ca_file is None and config.tls_verify() is True


def test_ca_file_replaces_the_trust_list(env, monkeypatch, tmp_path):
    bundle = tmp_path / "home" / "roots.pem"
    bundle.parent.mkdir()
    bundle.write_bytes(Path(certifi.where()).read_bytes())
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    write_env_file(env, "RECIPE_CA_FILE=~/roots.pem\n")
    config = load_config(env)
    assert config.ca_file == bundle
    context = config.tls_verify()
    assert isinstance(context, ssl.SSLContext) and context.verify_mode == ssl.CERT_REQUIRED
    assert context.cert_store_stats()["x509_ca"] > 0


@pytest.mark.parametrize("name", ["missing.pem", "empty.pem", "not-a-bundle.pem", "relative"])
def test_unusable_ca_file_is_rejected_without_echoing_it(env, tmp_path, name):
    (tmp_path / "empty.pem").write_text("")
    (tmp_path / "not-a-bundle.pem").write_text("private text\n")
    env["RECIPE_CA_FILE"] = name if name == "relative" else str(tmp_path / name)
    with pytest.raises(ConfigError, match="RECIPE_CA_FILE") as error:
        load_config(env)
    assert name not in str(error.value) and "private" not in str(error.value)


def test_bracketed_ipv6_with_port_is_valid(env):
    env["RECIPE_OLLAMA_URL"] = "http://[::1]:11434/"
    assert load_config(env).ollama_url == "http://[::1]:11434"


@pytest.mark.parametrize("var", ["RECIPE_WORK_ROOT", "RECIPE_ENV_FILE"])
@pytest.mark.parametrize("value", ["~nosuchuser/x", "/invalid\0/path"])
def test_invalid_path_is_rejected_without_echoing_it(env, var, value):
    env[var] = value
    with pytest.raises(ConfigError, match=var) as exc:
        load_config(env)
    assert value not in str(exc.value)


@pytest.mark.parametrize("value, days", [("0", 0), (" 14 ", 14), ("030", 30), ("3650", 3650)])
def test_retention_days(env, value, days):
    env["RECIPE_RETENTION_DAYS"] = value
    assert load_config(env).retention_days == days


@pytest.mark.parametrize("value", ["-1", "1.5", "7d", "3651", "１", "99999999999999999999"])
def test_invalid_retention_days_are_rejected(env, value):
    env["RECIPE_RETENTION_DAYS"] = value
    with pytest.raises(ConfigError, match="RECIPE_RETENTION_DAYS must be a whole number of days from 0 to 3650"):
        load_config(env)


@pytest.mark.parametrize("var, field, value", [
    ("RECIPE_MAX_VIDEO_MINUTES", "max_video_minutes", "1"),
    ("RECIPE_MAX_VIDEO_MINUTES", "max_video_minutes", "45"),
    ("RECIPE_MAX_DOWNLOAD_MB", "max_download_mb", "200"),
    ("RECIPE_MAX_FRAMES", "max_frames", "24"),
    ("RECIPE_MAX_TEMP_DISK_MB", "max_temp_disk_mb", "64"),
    ("RECIPE_MAX_STEP_IMAGES", "max_step_images", "3"),
    ("RECIPE_MAX_STEP_IMAGES", "max_step_images", "0"),  # no step images
])
def test_lower_resource_limits(env, var, field, value):
    env[var] = value
    assert getattr(load_config(env), field) == int(value)


@pytest.mark.parametrize("var, message", [
    ("RECIPE_MAX_VIDEO_MINUTES", "a whole number of minutes from 1 to 60"),
    ("RECIPE_MAX_DOWNLOAD_MB", "a whole number of MiB from 1 to 512"),
    ("RECIPE_MAX_FRAMES", "a whole number of frames from 1 to 60"),
    ("RECIPE_MAX_TEMP_DISK_MB", "a whole number of MiB from 64 to 2048"),
])
@pytest.mark.parametrize("value", ["0", "-1", "2.5", "99999", "lots"])
def test_resource_limits_cannot_be_raised_or_invalid(env, var, message, value):
    env[var] = value
    with pytest.raises(ConfigError, match=f"^{var} must be {message}$"):
        load_config(env)


@pytest.mark.parametrize("value", ["11", "-1", "2.5", "lots"])
def test_step_image_limit_cannot_be_raised_or_invalid(env, value):
    env["RECIPE_MAX_STEP_IMAGES"] = value
    message = "^RECIPE_MAX_STEP_IMAGES must be a whole number of step images from 0 to 10$"
    with pytest.raises(ConfigError, match=message):
        load_config(env)


def test_work_root_must_be_absolute(env):
    env["RECIPE_WORK_ROOT"] = "relative/work"
    with pytest.raises(ConfigError, match="RECIPE_WORK_ROOT"):
        load_config(env)


def test_work_root_expands_home(env, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    env["RECIPE_WORK_ROOT"] = "~/recipe-work"
    assert load_config(env).work_root == tmp_path / "recipe-work"


def test_relative_xdg_directories_are_ignored(env, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    env |= {"XDG_CONFIG_HOME": "relative/config", "XDG_CACHE_HOME": "relative/cache", "XDG_DATA_HOME": "relative/data"}
    config = load_config(env)
    assert config.env_file == tmp_path / ".config" / "recipe" / "importer.env"
    assert config.work_root == tmp_path / ".cache" / "recipe"
    assert config.whisper_model_dir == tmp_path / ".local" / "share" / "recipe" / "models"


def test_unset_xdg_data_home_uses_default(env, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    del env["XDG_DATA_HOME"]
    assert load_config(env).whisper_model_dir == tmp_path / ".local" / "share" / "recipe" / "models"


def test_model_dir_comes_only_from_the_injected_environment(env, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "process-data"))
    config = load_config(env)
    assert config.whisper_model_dir == tmp_path / "data" / "recipe" / "models"
    direct = Config(None, None, DEFAULT_OLLAMA_URL, DEFAULT_OLLAMA_MODEL, config.work_root, config.env_file)
    assert direct.whisper_model_dir is None  # a Config built directly never reads the process environment
