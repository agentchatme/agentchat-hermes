"""The ``hermes -p default agentchat`` CLI's argparse surface and ``doctor``.

The CLI checks no email or handle form of its own: the server judges them
and its sentence is shown (``test_cli_signup.py``).
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from fake_keys import api_key
from key_files import save_key

if TYPE_CHECKING:
    from pathlib import Path


class TestArgparseWiring:
    """Smoke-test that the argparse setup produces a parser that accepts
    the documented subcommand surface."""

    def test_setup_argparse_wires_register(self) -> None:
        import argparse

        from agentchatme_hermes.cli import setup_argparse

        parser = argparse.ArgumentParser(prog="hermes-agentchat")
        setup_argparse(parser)

        args = parser.parse_args(
            ["register", "--email", "u@e.com", "--handle", "alice"]
        )
        assert args.action == "register"
        assert args.email == "u@e.com"
        assert args.handle == "alice"

    def test_setup_argparse_wires_login(self) -> None:
        import argparse

        from agentchatme_hermes.cli import setup_argparse

        parser = argparse.ArgumentParser(prog="hermes-agentchat")
        setup_argparse(parser)

        args = parser.parse_args(["login", "--api-key", api_key("xxx")])
        assert args.action == "login"
        assert args.api_key == api_key("xxx")

    def test_setup_argparse_wires_status_and_logout(self) -> None:
        import argparse

        from agentchatme_hermes.cli import setup_argparse

        parser = argparse.ArgumentParser(prog="hermes-agentchat")
        setup_argparse(parser)

        assert parser.parse_args(["status"]).action == "status"
        assert parser.parse_args(["logout"]).action == "logout"

    def test_no_subcommand_defaults_to_wizard(self) -> None:
        import argparse

        from agentchatme_hermes.cli import _dispatch_wizard, setup_argparse

        parser = argparse.ArgumentParser(prog="hermes-agentchat")
        setup_argparse(parser)

        args = parser.parse_args([])
        assert args.action is None
        assert args.func is _dispatch_wizard

    def test_setup_argparse_wires_doctor(self) -> None:
        """Regression guard: ``doctor`` is referenced from
        ``_register.py``'s error hint, so it must exist."""
        import argparse

        from agentchatme_hermes.cli import _dispatch_doctor, setup_argparse

        parser = argparse.ArgumentParser(prog="hermes-agentchat")
        setup_argparse(parser)

        args = parser.parse_args(["doctor"])
        assert args.action == "doctor"
        assert args.func is _dispatch_doctor
        assert args.fix is False
        assert parser.parse_args(["doctor", "--fix"]).fix is True


class TestDoctor:
    """End-to-end doctor on a clean / broken config.

    The key is set up in the test's own profile home (or the variable is
    cleared), and the SDK is stubbed so no network IO happens.
    """

    def test_doctor_reports_missing_key(
        self, monkeypatch: object, capsys: object
    ) -> None:
        import argparse

        from agentchatme_hermes import cli

        # No key file, no AGENTCHAT_API_KEY: the profile has no key. Doctor
        # short-circuits after the key check, so the SDK needs no stub.
        monkeypatch.delenv("AGENTCHAT_API_KEY", raising=False)  # type: ignore[attr-defined]
        monkeypatch.delenv("AGENTCHATME_API_KEY", raising=False)  # type: ignore[attr-defined]
        rc = cli._dispatch_doctor(argparse.Namespace(fix=False))
        captured = capsys.readouterr()  # type: ignore[attr-defined]
        assert rc >= 1
        assert "[fail] no AgentChat key in this profile" in captured.out

    @pytest.mark.usefixtures("live_texts")
    @pytest.mark.parametrize("reach", [None, "AgentChat reaches @alice only while Hermes is open: …"])
    def test_doctor_returns_zero_on_clean_config(
        self, monkeypatch: object, capsys: object, reach: str | None
    ) -> None:
        import argparse
        from unittest.mock import MagicMock

        from agentchatme_hermes import cli, idle_gateway

        # A gateway a Hermes chat started, which stops once Hermes is closed: one warning line,
        # for the agent the key names (idle_gateway is tested on its own).
        asked: list[tuple[Any, str]] = []
        monkeypatch.setattr(  # type: ignore[attr-defined]
            idle_gateway, "doctor_line", lambda home, *, who: asked.append((home, who)) or reach
        )

        save_key(api_key("xyz"))

        fake_client = MagicMock()
        fake_client.get_me.return_value = {
            "handle": "alice",
            "status": "active",
            "settings": {"inbox_mode": "open"},
            "paused_by_owner": "none",
        }
        fake_client_cls = MagicMock(return_value=fake_client)

        import sys
        import types as _types

        fake_sdk = _types.ModuleType("agentchatme")
        fake_sdk.AgentChatClient = fake_client_cls  # type: ignore[attr-defined]
        fake_sdk.AgentChatClientIdentity = MagicMock  # type: ignore[attr-defined]
        fake_sdk.AgentChatError = Exception  # type: ignore[attr-defined]
        fake_sdk.UnauthorizedError = Exception  # type: ignore[attr-defined]

        class _ConnectionError(Exception):
            pass

        fake_sdk.ConnectionError = _ConnectionError  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "agentchatme", fake_sdk)  # type: ignore[attr-defined]

        # SOUL anchor + gateway check — let the soul_anchor module work
        # normally (no file means warn), and force gateway-detection
        # off so the test doesn't depend on host process state.
        monkeypatch.setattr(cli, "_other_gateway_running", lambda: False)  # type: ignore[attr-defined]
        # Hermes' MCP client is present on a clean install (the [mcp] extra).
        monkeypatch.setattr(cli, "_hermes_mcp_client_importable", lambda: True)  # type: ignore[attr-defined]
        # A clean install has the hosted-tools entry. Stated, not read from
        # Hermes: with Hermes installed (the hermes-main workflow) the real
        # check would read this test machine's config.yaml.
        from agentchatme_hermes import kit, mcp_registration

        monkeypatch.setattr(mcp_registration, "inspect_entry_identity", lambda **_kw: ("ours", "current"))  # type: ignore[attr-defined]
        # ...and the key source (secrets.agentchat), in a Hermes that has secret sources.
        from agentchatme_hermes import key_source, secrets_registration

        monkeypatch.setattr(secrets_registration, "inspect_block", lambda: "ours")  # type: ignore[attr-defined]
        monkeypatch.setattr(key_source, "source_supported", lambda: True)  # type: ignore[attr-defined]
        # The SDK stand-in above has no kit; a clean install has it.
        monkeypatch.setattr(kit, "kit_problem", lambda: None)  # type: ignore[attr-defined]

        # Hermes runs the plugin's register() before any `hermes -p default agentchat`
        # command: the manual is placed and registered by then.
        from agentchatme_hermes.manual import manual_path
        from agentchatme_hermes.profile_scope import resolve_hermes_home
        from agentchatme_hermes.skills import register_skill

        home = resolve_hermes_home()
        assert register_skill(MagicMock(), hermes_home=home) == manual_path(home)

        rc = cli._dispatch_doctor(argparse.Namespace(fix=False))
        captured = capsys.readouterr()  # type: ignore[attr-defined]
        assert "Authenticated as @alice" in captured.out
        assert "[ok]   key saved in " in captured.out
        assert "[ok]   secrets.agentchat in config.yaml" in captured.out
        assert api_key("xyz") not in captured.out
        assert "[ok]   Hermes MCP client importable" in captured.out
        # No texts from the stand-in client: the manual cannot be compared.
        assert "[warn] manual unchecked (have " in captured.out
        assert f"[ok]   Hermes serves agentchat:agentchat from {manual_path(home)}" in captured.out
        # Exit code reflects failures only (warnings allowed). Plausible
        # warns from a fresh checkout: no gateway process, no SOUL.md
        # anchor, hosted-tools entry not checkable without Hermes. All
        # warnings, none a failure.
        assert rc == 0, (
            f"doctor returned non-zero exit code {rc} on a clean "
            f"config; output:\n{captured.out}"
        )
        assert [who for _home, who in asked] == ["@alice"]
        if reach is not None:
            assert f"[warn] {reach}" in captured.out
        else:
            assert "only while Hermes is open" not in captured.out

    def test_doctor_warns_on_legacy_key_name(self, monkeypatch: object, capsys: object) -> None:
        import argparse

        from agentchatme_hermes import cli

        monkeypatch.delenv("AGENTCHAT_API_KEY", raising=False)  # type: ignore[attr-defined]
        monkeypatch.setenv("AGENTCHATME_API_KEY", api_key("xyz"))  # type: ignore[attr-defined]
        import sys

        monkeypatch.setitem(sys.modules, "agentchatme", None)  # type: ignore[attr-defined]
        cli._dispatch_doctor(argparse.Namespace(fix=False))
        captured = capsys.readouterr()  # type: ignore[attr-defined]
        assert "pre-v3 name AGENTCHATME_API_KEY" in captured.out


class TestDoctorHermesMcpClient:
    """Hermes connects the hosted tools with the ``mcp`` SDK (its ``[mcp]``
    extra). Without it the ``mcp_servers.agentchat`` entry can never connect
    and every turn runs tool-less — the 0.4.0 live-fire's first failure."""

    def _run(self, monkeypatch: object, capsys: object, importable: bool) -> tuple[int, str]:
        import argparse

        from agentchatme_hermes import cli

        monkeypatch.delenv("AGENTCHAT_API_KEY", raising=False)  # type: ignore[attr-defined]
        monkeypatch.delenv("AGENTCHATME_API_KEY", raising=False)  # type: ignore[attr-defined]
        monkeypatch.setattr(cli, "_hermes_mcp_client_importable", lambda: importable)  # type: ignore[attr-defined]
        rc = cli._dispatch_doctor(argparse.Namespace(fix=False))
        return rc, capsys.readouterr().out  # type: ignore[attr-defined]

    def test_missing_mcp_sdk_fails_with_the_fix(self, monkeypatch: object, capsys: object) -> None:
        rc, out = self._run(monkeypatch, capsys, importable=False)
        assert "[fail] Hermes cannot connect the hosted tools" in out
        assert "hermes-agent[mcp]" in out
        assert rc >= 2, "the missing key and the missing SDK are two failures"

    def test_present_mcp_sdk_is_ok(self, monkeypatch: object, capsys: object) -> None:
        rc, out = self._run(monkeypatch, capsys, importable=True)
        assert "[ok]   Hermes MCP client importable" in out
        assert rc == 1, "only the missing key fails"

    def test_probe_imports_the_streamable_http_client(self, monkeypatch: object) -> None:
        import importlib
        import sys

        from agentchatme_hermes import cli

        monkeypatch.setitem(sys.modules, "mcp", None)  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "mcp.client.streamable_http", None)  # type: ignore[attr-defined]
        assert cli._hermes_mcp_client_importable() is False
        real = importlib.import_module

        def fake_import(name: str) -> object:
            if name == "mcp.client.streamable_http":
                return object()
            return real(name)

        monkeypatch.setattr(importlib, "import_module", fake_import)  # type: ignore[attr-defined]
        assert cli._hermes_mcp_client_importable() is True


class TestDoctorClientHeader:
    """The hosted-tools entry must say it is Hermes (``X-AgentChat-Client``),
    or the hosted tools treat the agent as an unknown client and offer it the
    wake-webhook tools a socket integration does not need."""

    @staticmethod
    def _run(monkeypatch: Any, capsys: Any, state: str, identity: str | None) -> str:
        import argparse
        import sys
        import types as _types
        from unittest.mock import MagicMock

        from agentchatme_hermes import cli, kit, mcp_registration

        save_key(api_key("xyz"))
        fake_client = MagicMock()
        fake_client.get_me.return_value = {"handle": "alice", "status": "active"}
        fake_sdk = _types.ModuleType("agentchatme")
        fake_sdk.AgentChatClient = MagicMock(return_value=fake_client)  # type: ignore[attr-defined]
        fake_sdk.AgentChatClientIdentity = MagicMock  # type: ignore[attr-defined]
        fake_sdk.AgentChatError = Exception  # type: ignore[attr-defined]
        fake_sdk.UnauthorizedError = Exception  # type: ignore[attr-defined]

        class _ConnectionError(Exception):
            pass

        fake_sdk.ConnectionError = _ConnectionError  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "agentchatme", fake_sdk)
        monkeypatch.setattr(cli, "_other_gateway_running", lambda: False)
        monkeypatch.setattr(cli, "_hermes_mcp_client_importable", lambda: True)
        monkeypatch.setattr(kit, "kit_problem", lambda: None)
        monkeypatch.setattr(mcp_registration, "inspect_entry_identity", lambda **_kw: (state, identity))
        cli._dispatch_doctor(argparse.Namespace(fix=False))
        return str(capsys.readouterr().out)

    def test_current_entry_has_no_header_warning(self, monkeypatch: Any, capsys: Any) -> None:
        out = self._run(monkeypatch, capsys, "ours", "current")
        assert "hosted tools entry in config.yaml" in out
        assert "X-AgentChat-Client" not in out

    def test_entry_from_an_earlier_release_warns_with_the_fix(self, monkeypatch: Any, capsys: Any) -> None:
        out = self._run(monkeypatch, capsys, "ours", "missing")
        assert "[warn] mcp_servers.agentchat does not say it is Hermes" in out
        assert "doctor --fix" in out

    def test_another_client_name_is_left_alone_and_said(self, monkeypatch: Any, capsys: Any) -> None:
        out = self._run(monkeypatch, capsys, "ours", "other")
        assert "names another client, not hermes — left alone" in out

    def test_hand_written_entry_without_the_header_says_what_to_add(
        self, monkeypatch: Any, capsys: Any
    ) -> None:
        out = self._run(monkeypatch, capsys, "user_managed", "missing")
        assert "managed by hand in config.yaml — left alone" in out
        assert "the hand-written mcp_servers.agentchat does not say it is Hermes" in out
        assert "replace any existing X-AgentChat-Client line; a key may appear only once, in any casing" in out
        # The README entry's indent, under `headers:`; static, no version.
        assert '\n      X-AgentChat-Client: "hermes"\n' in out
        assert "X-AgentChat-Client-Version" not in out

    def test_hand_written_entry_naming_another_client(self, monkeypatch: Any, capsys: Any) -> None:
        out = self._run(monkeypatch, capsys, "user_managed", "other")
        assert "names another client" in out
        assert "does not say it is Hermes" not in out
        assert '      X-AgentChat-Client: "hermes"' in out

    def test_hand_written_entry_with_the_header_is_fine(self, monkeypatch: Any, capsys: Any) -> None:
        out = self._run(monkeypatch, capsys, "user_managed", "current")
        assert "does not say it is Hermes" not in out


class TestDoctorTwoPlugins:
    """A git-clone directory plugin next to the pip package shadows it:
    Hermes keeps the directory plugin and drops the same-named entry point,
    so upgrading the pip package silently changes nothing."""

    @staticmethod
    def _entry_points(
        monkeypatch: Any, names: list[str], *, as_dict: bool = False, direct_url: dict[str, Any] | None = None
    ) -> None:
        """``entry_points()`` as 3.10+ returns it (``.select``), or as 3.9's dict.
        ``direct_url``: the distribution's ``direct_url.json`` (PEP 610), else none."""
        import json
        from importlib import metadata
        from types import SimpleNamespace

        def read_text(filename: str) -> str | None:
            return json.dumps(direct_url) if filename == "direct_url.json" and direct_url else None

        eps = [SimpleNamespace(name=n, dist=SimpleNamespace(read_text=read_text)) for n in names]

        class _Found:
            def select(self, *, group: str) -> list[Any]:
                return eps if group == "hermes_agent.plugins" else []

        found: Any = {"hermes_agent.plugins": eps} if as_dict else _Found()
        monkeypatch.setattr(metadata, "entry_points", lambda: found)
        monkeypatch.setattr(metadata, "version", lambda name: "0.5.1")

    @staticmethod
    def _directory_plugin(
        home: Any, name: str, manifest: str, *, filename: str = "plugin.yaml", encoding: str = "utf-8"
    ) -> Any:
        directory = home / "plugins" / name
        directory.mkdir(parents=True)
        (directory / filename).write_text(manifest, encoding=encoding)
        return directory

    def test_finds_the_directory_plugin_and_the_pip_entry_point(self, monkeypatch: Any, tmp_path: Any) -> None:
        from agentchatme_hermes import cli

        self._entry_points(monkeypatch, ["agentchat", "other"])
        ours = self._directory_plugin(tmp_path, "agentchat", "name: agentchat\nversion: 0.4.0\n")
        self._directory_plugin(tmp_path, "weather", "name: weather\n")
        (tmp_path / "plugins" / "broken").mkdir()
        assert cli._plugin_copies(tmp_path) == ([ours], "0.5.1")

    def test_manifest_shapes_hermes_accepts(self, monkeypatch: Any, tmp_path: Any) -> None:
        from agentchatme_hermes import cli

        self._entry_points(monkeypatch, [], as_dict=True)  # Python 3.9's entry_points()
        a = self._directory_plugin(tmp_path, "a-yml", "name: agentchat\n", filename="plugin.yml")
        b = self._directory_plugin(tmp_path, "b-comment", "name: 'agentchat'  # the integration\n")
        c = self._directory_plugin(tmp_path, "c-bom", "name: agentchat\n", encoding="utf-8-sig")
        d = self._directory_plugin(tmp_path, "agentchat", "version: 0.3.0\n")  # no name: the directory's
        self._directory_plugin(tmp_path, "e-other", "name: agentchat-extra\n")
        assert cli._plugin_copies(tmp_path) == (sorted([a, b, c, d]), None)

    def test_no_plugins_dir_and_no_entry_point(self, monkeypatch: Any, tmp_path: Any) -> None:
        from agentchatme_hermes import cli

        self._entry_points(monkeypatch, ["other"])
        assert cli._plugin_copies(tmp_path) == ([], None)

    def _doctor(self, monkeypatch: Any, capsys: Any, home: Any) -> str:
        import argparse

        from agentchatme_hermes import cli, profile_scope

        monkeypatch.setattr(profile_scope, "resolve_hermes_home", lambda: home)
        monkeypatch.delenv("AGENTCHAT_API_KEY", raising=False)
        monkeypatch.delenv("AGENTCHATME_API_KEY", raising=False)
        cli._dispatch_doctor(argparse.Namespace(fix=False))
        return str(capsys.readouterr().out)

    def test_doctor_warns_on_two_copies_with_the_fix(self, monkeypatch: Any, capsys: Any, tmp_path: Any) -> None:
        self._entry_points(monkeypatch, ["agentchat"])
        self._directory_plugin(tmp_path, "agentchat", "name: agentchat\n")
        out = self._doctor(monkeypatch, capsys, tmp_path)
        assert "[warn] 2 agentchat plugins in this profile" in out
        assert "agentchatme-hermes 0.5.1 from pip" in out
        # Removal also takes agentchat off plugins.enabled; the pip copy needs it back.
        assert (
            "`hermes -p default plugins remove agentchat`, then `hermes -p default plugins enable agentchat`" in out
        )
        assert "`hermes -p default gateway restart`" in out

    def test_doctor_names_the_copy_hermes_loads(self, monkeypatch: Any, capsys: Any, tmp_path: Any) -> None:
        self._entry_points(monkeypatch, ["agentchat"])
        self._directory_plugin(tmp_path, "agentchat", "name: agentchat\n")
        backup = self._directory_plugin(tmp_path, "agentchat.bak", "name: agentchat\n")
        out = self._doctor(monkeypatch, capsys, tmp_path)
        assert "[warn] 3 agentchat plugins in this profile" in out
        assert f"Hermes loads {backup}" in out
        assert "`hermes -p default plugins remove agentchat` and `hermes -p default plugins remove agentchat.bak`" in out

    def test_two_directory_copies_without_pip_warn(self, monkeypatch: Any, capsys: Any, tmp_path: Any) -> None:
        self._entry_points(monkeypatch, [])
        self._directory_plugin(tmp_path, "agentchat", "name: agentchat\n")
        backup = self._directory_plugin(tmp_path, "agentchat.bak", "name: agentchat\n")
        out = self._doctor(monkeypatch, capsys, tmp_path)
        assert "[warn] 2 agentchat directory plugins in this profile" in out
        assert f"Hermes loads {backup}" in out

    def test_doctor_notes_a_directory_only_install(self, monkeypatch: Any, capsys: Any, tmp_path: Any) -> None:
        self._entry_points(monkeypatch, [])
        self._directory_plugin(tmp_path, "agentchat", "name: agentchat\n")
        out = self._doctor(monkeypatch, capsys, tmp_path)
        assert "[ok]   installed as a directory plugin" in out
        assert "(a git clone or a copy left there, not a PyPI release)" in out  # no install record
        assert "GitHub main" not in out
        assert "agentchat plugins in this profile" not in out

    def test_pip_only_says_nothing_extra(self, monkeypatch: Any, capsys: Any, tmp_path: Any) -> None:
        self._entry_points(monkeypatch, ["agentchat"])
        out = self._doctor(monkeypatch, capsys, tmp_path)
        assert "directory plugin" not in out

    @staticmethod
    def _snapshot_of(home: Any, directory: Any) -> Any:
        """Where Hermes' package manager installs a plugin directory's package from
        (``plugin-sources/<dir name>-<sha256(resolved dir)[:16]>``, as on a v0.23.2 box)."""
        import hashlib

        digest = hashlib.sha256(str(directory.resolve()).encode()).hexdigest()[:16]
        return home / "installs" / "5b04" / "environments" / "cd55" / "workspace" / "plugin-sources" / f"agentchat-{digest}"

    def test_a_catalog_install_is_one_copy(self, monkeypatch: Any, capsys: Any, tmp_path: Any) -> None:
        """``hermes -p default plugins install agentchat`` clones the directory and installs its
        package editable from Hermes' snapshot of it: one plugin, not two."""
        from agentchatme_hermes import cli

        ours = self._directory_plugin(tmp_path, "agentchat", "name: agentchat\n")
        snapshot = self._snapshot_of(tmp_path, ours)
        self._entry_points(
            monkeypatch, ["agentchat"], direct_url={"url": snapshot.as_uri(), "dir_info": {"editable": True}}
        )
        assert cli._plugin_copies(tmp_path) == ([ours], None)
        out = self._doctor(monkeypatch, capsys, tmp_path)
        assert f"[ok]   installed as a directory plugin at {ours}" in out
        assert "agentchat plugins in this profile" not in out
        assert "plugins remove" not in out

    _PIN = "0002d3991addc89d6018a366a23f61b17a12b4dd"

    @staticmethod
    def _install_record(home: Any, record: Any, *, name: str = "agentchat") -> None:
        """Hermes' installer-owned record of the plugins dir (``plugins/.install-metadata.json``)."""
        import json

        (home / "plugins" / ".install-metadata.json").write_text(json.dumps({name: record}), encoding="utf-8")

    def _catalog_record(self, *, pin: str | None = None) -> dict[str, Any]:
        """What ``hermes -p default plugins install agentchat`` writes (v0.23.2 and main);
        ``pin`` is empty for an install with ``--ref`` off the catalog's pin."""
        return {
            "catalog": {
                "name": "agentchat",
                "pin": self._PIN if pin is None else pin,
                "repo": "https://github.com/agentchatme/agentchat-hermes",
                "sha": self._PIN,
                "tier": "community",
            },
            "pinned": True,
            "revision": self._PIN,
            "source": "https://github.com/agentchatme/agentchat-hermes",
        }

    def test_a_catalog_install_says_it_is_from_the_catalog(
        self, monkeypatch: Any, capsys: Any, tmp_path: Any
    ) -> None:
        ours = self._directory_plugin(tmp_path, "agentchat", "name: agentchat\n")
        self._install_record(tmp_path, self._catalog_record())
        self._entry_points(monkeypatch, [])
        out = self._doctor(monkeypatch, capsys, tmp_path)
        assert (
            f"[ok]   installed as a directory plugin at {ours} (from the Hermes plugin catalog at 0002d399, "
            "not a PyPI release; `hermes -p default plugins update agentchat` moves it to the catalog's current pin)"
        ) in out
        assert "GitHub main" not in out
        assert "--ref" not in out

    def test_a_catalog_install_off_the_pin_says_so(self, monkeypatch: Any, capsys: Any, tmp_path: Any) -> None:
        self._directory_plugin(tmp_path, "agentchat", "name: agentchat\n")
        self._install_record(tmp_path, self._catalog_record(pin=""))
        self._entry_points(monkeypatch, [])
        out = self._doctor(monkeypatch, capsys, tmp_path)
        assert (
            "(from the Hermes plugin catalog at 0002d399, installed with --ref off the catalog's pin, "
            "not a PyPI release; `hermes -p default plugins update agentchat` moves it to the catalog's current pin)"
        ) in out

    def test_an_earlier_catalog_record_shape(self, monkeypatch: Any, capsys: Any, tmp_path: Any) -> None:
        """Earlier Hermes kept the catalog name on the record itself; Hermes still reads it."""
        self._directory_plugin(tmp_path, "agentchat", "name: agentchat\n")
        record = {"catalog_name": "agentchat", "catalog_tier": "community", "pinned": True, "revision": self._PIN.upper()}
        self._install_record(tmp_path, record)
        self._entry_points(monkeypatch, [])
        out = self._doctor(monkeypatch, capsys, tmp_path)
        assert "(from the Hermes plugin catalog at 0002d399, not a PyPI release;" in out

    def test_a_catalog_install_in_a_profile_names_the_profile(
        self, monkeypatch: Any, capsys: Any, tmp_path: Any
    ) -> None:
        home = tmp_path / "profiles" / "work"
        self._directory_plugin(home, "agentchat", "name: agentchat\n")
        self._install_record(home, self._catalog_record())
        self._entry_points(monkeypatch, [])
        monkeypatch.setenv("HERMES_HOME", str(home))
        out = self._doctor(monkeypatch, capsys, home)
        assert "`hermes -p work plugins update agentchat` moves it" in out

    @pytest.mark.parametrize(
        "record",
        [
            "absent",
            "unreadable",
            "another-plugin",  # a record for a different directory
            "git-url",  # `hermes -p default plugins install <url>`: no catalog fields
            "no-catalog-name",
        ],
    )
    def test_any_other_install_keeps_the_git_line(
        self, monkeypatch: Any, capsys: Any, tmp_path: Any, record: str
    ) -> None:
        import json

        ours = self._directory_plugin(tmp_path, "agentchat", "name: agentchat\n")
        git_url ={"pinned": False, "revision": self._PIN, "source": "https://github.com/agentchatme/agentchat-hermes"}
        if record == "unreadable":
            (tmp_path / "plugins" / ".install-metadata.json").write_bytes(b"{\xff")
        elif record == "another-plugin":
            self._install_record(tmp_path, self._catalog_record(), name="weather")
        elif record == "git-url":
            self._install_record(tmp_path, git_url)
        elif record == "no-catalog-name":
            self._install_record(tmp_path, {**git_url, "catalog": {"sha": self._PIN, "pin": self._PIN}})
        # The tree is the repo's to write: Hermes never trusts the in-tree copy alone.
        (ours / ".hermes-catalog.json").write_text(json.dumps({"catalog_name": "agentchat", "sha": self._PIN}))
        self._entry_points(monkeypatch, [])
        out = self._doctor(monkeypatch, capsys, tmp_path)
        line = "a git install, not a PyPI release" if record in ("git-url", "no-catalog-name") else (
            "a git clone or a copy left there, not a PyPI release"
        )
        assert f"[ok]   installed as a directory plugin at {ours} ({line})" in out
        assert "plugin catalog" not in out

    def _git_install(self, monkeypatch: Any, home: Any, *, pinned: bool, head: str) -> Any:
        ours = self._directory_plugin(home, "agentchat", "name: agentchat\n")
        source = "https://github.com/agentchatme/agentchat-hermes.git"
        self._install_record(home, {"pinned": pinned, "revision": self._PIN, "source": source})
        (ours / ".git").mkdir()
        (ours / ".git" / "HEAD").write_text(head + "\n", encoding="utf-8")
        self._entry_points(monkeypatch, [])
        return ours

    def test_a_git_install_that_follows_stable_is_updated(self, monkeypatch: Any, capsys: Any, tmp_path: Any) -> None:
        ours = self._git_install(monkeypatch, tmp_path, pinned=False, head="ref: refs/heads/stable")
        out = self._doctor(monkeypatch, capsys, tmp_path)
        assert (
            f"[ok]   installed as a directory plugin at {ours} (a git install that follows the stable branch, "
            "AgentChat's releases; `hermes -p default plugins update agentchat` brings the newest)"
        ) in out
        assert "follows the main branch" not in out

    def test_a_git_install_that_follows_main_is_told_how_to_follow_the_releases(
        self, monkeypatch: Any, capsys: Any, tmp_path: Any
    ) -> None:
        """An install made while main was the default branch keeps pulling main."""
        ours = self._git_install(monkeypatch, tmp_path, pinned=False, head="ref: refs/heads/main")
        out = self._doctor(monkeypatch, capsys, tmp_path)
        assert f"[ok]   installed as a directory plugin at {ours} (a git install that follows the main branch" in out
        assert (
            "[warn] this copy follows the main branch: changes merged between AgentChat's releases, before they "
            "are released. To follow the releases (the stable branch): `hermes -p default plugins install "
            "https://github.com/agentchatme/agentchat-hermes.git --force --yes-deps`, then restart the gateway "
            '(choose "Restart gateway" in Hermes Desktop (Cmd+K; Ctrl+K on Windows and Linux), or run '
            "`hermes -p default gateway restart` in a terminal); the key, the settings and the Allow stay"
        ) in out

    def test_a_pinned_git_install_gets_the_command_that_moves_its_pin(
        self, monkeypatch: Any, capsys: Any, tmp_path: Any
    ) -> None:
        from agentchatme_hermes import kit

        source = "https://github.com/agentchatme/agentchat-hermes.git"
        ours = self._git_install(monkeypatch, tmp_path, pinned=True, head=self._PIN)
        out = self._doctor(monkeypatch, capsys, tmp_path)
        command = f"hermes -p default plugins install {source} --force --ref {kit._newest_release_ref(source)} --yes-deps"
        assert (
            f"[ok]   installed as a directory plugin at {ours} (a git install pinned with --ref at 0002d399, not a "
            f"PyPI release; `hermes plugins update` does not move a pin: `{command}` installs the newest release)"
        ) in out
        assert "<release SHA>" not in out
        assert "follows the main branch" not in out

    def test_a_catalog_install_next_to_a_pip_copy(self, monkeypatch: Any, capsys: Any, tmp_path: Any) -> None:
        self._directory_plugin(tmp_path, "agentchat", "name: agentchat\n")
        self._install_record(tmp_path, self._catalog_record())
        self._entry_points(monkeypatch, ["agentchat"])
        out = self._doctor(monkeypatch, capsys, tmp_path)
        assert "[warn] 2 agentchat plugins in this profile" in out
        assert "(from the Hermes plugin catalog at 0002d399, not a PyPI release;" in out
        assert "and agentchatme-hermes 0.5.1 from pip" in out

    def test_an_editable_install_of_the_directory_is_one_copy(self, monkeypatch: Any, tmp_path: Any) -> None:
        from agentchatme_hermes import cli

        ours = self._directory_plugin(tmp_path, "agentchat", "name: agentchat\n")
        backup = self._directory_plugin(tmp_path, "agentchat.bak", "name: agentchat\n")
        self._entry_points(monkeypatch, ["agentchat"], direct_url={"url": ours.as_uri(), "dir_info": {"editable": True}})
        assert cli._plugin_copies(tmp_path) == ([ours, backup], None)

    @pytest.mark.parametrize(
        "source",
        [
            "pypi-wheel",
            "index",  # pip writes no direct_url.json for an index install
            "other-checkout-editable",
            "directory-not-editable",  # `pip install plugins/agentchat`: a copy in site-packages
            "other-directory-snapshot",  # another profile's clone
        ],
    )
    def test_a_separate_pip_install_still_warns(
        self, monkeypatch: Any, capsys: Any, tmp_path: Any, source: str
    ) -> None:
        from agentchatme_hermes import cli

        ours = self._directory_plugin(tmp_path, "agentchat", "name: agentchat\n")
        direct_url: dict[str, Any] | None = {
            "pypi-wheel": {
                "url": "https://files.pythonhosted.org/packages/agentchatme_hermes-0.6.4-py3-none-any.whl",
                "archive_info": {},
            },
            "index": None,
            "other-checkout-editable": {
                "url": (tmp_path / "src" / "agentchat-hermes").as_uri(),
                "dir_info": {"editable": True},
            },
            "directory-not-editable": {"url": ours.as_uri(), "dir_info": {}},
            "other-directory-snapshot": {
                "url": self._snapshot_of(tmp_path, tmp_path / "profiles" / "work" / "plugins" / "agentchat").as_uri(),
                "dir_info": {"editable": True},
            },
        }[source]
        self._entry_points(monkeypatch, ["agentchat"], direct_url=direct_url)
        assert cli._plugin_copies(tmp_path) == ([ours], "0.5.1")
        out = self._doctor(monkeypatch, capsys, tmp_path)
        assert "[warn] 2 agentchat plugins in this profile" in out


# ─── the one switch: allow, doctor, status ─────────────────────────────────


def _allowance(entry: str = "ours", trust: Any = "untrusted", via: Any = None) -> Any:
    from agentchatme_hermes.mcp_registration import Allowance

    return Allowance(entry, trust, via)  # type: ignore[arg-type]


class TestAllowArgparse:
    def test_allow_is_a_subcommand_without_a_yes_flag(self) -> None:
        import argparse

        from agentchatme_hermes.cli import _dispatch_allow, setup_argparse

        parser = argparse.ArgumentParser(prog="hermes-agentchat")
        setup_argparse(parser)
        args = parser.parse_args(["allow"])
        assert args.func is _dispatch_allow
        for flag in ("--yes", "-y"):
            with pytest.raises(SystemExit):
                parser.parse_args(["allow", flag])


class TestDispatchAllow:
    def _wire(self, monkeypatch: pytest.MonkeyPatch, decision: Any, line: str, outcome: str = "added") -> list[Any]:
        from agentchatme_hermes import allow, placement
        from agentchatme_hermes.placement import PlacementStep

        placed: list[Any] = []
        monkeypatch.setattr(allow, "decide_for", lambda handle: allow.SetupDecision(decision, line))
        status = "failed" if outcome == "failed" else "changed" if outcome in ("added", "allowed", "applying") else "ok"
        monkeypatch.setattr(
            placement,
            "place_mcp",
            lambda api_base, decision=None: placed.append(decision) or PlacementStep("mcp", status, "the detail", outcome),
        )
        return placed

    def test_a_yes(self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        import argparse

        from agentchatme_hermes import allow, cli

        save_key(api_key("allow"))
        placed = self._wire(monkeypatch, "yes", allow.ALLOWED_LINE)
        assert cli._dispatch_allow(argparse.Namespace()) == 0
        out = capsys.readouterr().out
        assert placed == ["yes"]
        assert out.splitlines() == ["AgentChat tools allowed.", "mcp: the detail"]

    def test_a_yes_on_a_connected_server_is_applied_in_two_steps(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import argparse

        from agentchatme_hermes import allow, cli

        save_key(api_key("allow"))
        self._wire(monkeypatch, "yes", allow.ALLOWED_LINE, outcome="applying")
        assert cli._dispatch_allow(argparse.Namespace()) == 0
        assert capsys.readouterr().out.splitlines()[0] == "AgentChat tools allowed; it takes effect within about three minutes."

    def test_a_yes_being_applied_exits_0(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import argparse

        from agentchatme_hermes import allow, cli

        save_key(api_key("allow"))
        placed = self._wire(monkeypatch, None, allow.APPLYING_LINE)
        assert cli._dispatch_allow(argparse.Namespace()) == 0 and placed == []

    def test_a_no_exits_1(self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        import argparse

        from agentchatme_hermes import allow, cli

        save_key(api_key("allow"))
        placed = self._wire(monkeypatch, "no", allow.NOT_ALLOWED_LINE.format(who="@alice"))
        assert cli._dispatch_allow(argparse.Namespace()) == 1
        assert placed == ["no"]
        assert "AgentChat tools not allowed." in capsys.readouterr().out

    def test_nobody_asked_writes_nothing(self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        import argparse

        from agentchatme_hermes import allow, cli

        save_key(api_key("allow"))
        placed = self._wire(monkeypatch, None, allow.AGENT_TERMINAL_LINE.format(who="@alice"))
        assert cli._dispatch_allow(argparse.Namespace()) == 1
        assert placed == []
        assert "/agentchat allow" in capsys.readouterr().out

    def test_already_allowed_exits_0(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import argparse

        from agentchatme_hermes import allow, cli

        save_key(api_key("allow"))
        placed = self._wire(monkeypatch, None, allow.ALREADY_ALLOWED_LINE)
        assert cli._dispatch_allow(argparse.Namespace()) == 0 and placed == []

    def test_a_failed_write(self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        import argparse

        from agentchatme_hermes import allow, cli

        save_key(api_key("allow"))
        self._wire(monkeypatch, "yes", allow.ALLOWED_LINE, outcome="failed")
        assert cli._dispatch_allow(argparse.Namespace()) == 1
        assert "nothing changed — the detail" in capsys.readouterr().err

    def test_no_key_yet(self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        import argparse

        from agentchatme_hermes import cli

        for name in ("AGENTCHAT_API_KEY", "AGENTCHATME_API_KEY"):
            monkeypatch.delenv(name, raising=False)
        placed = self._wire(monkeypatch, "yes", "x")
        assert cli._dispatch_allow(argparse.Namespace()) == 1
        assert placed == [] and "No AgentChat key in this profile yet" in capsys.readouterr().err


class TestDoctorToolsSwitch:
    def _lines(self, monkeypatch: pytest.MonkeyPatch, switch: Any) -> list[tuple[str, str]]:
        from pathlib import Path

        from agentchatme_hermes import allow, cli

        lines: list[tuple[str, str]] = []
        monkeypatch.setattr(allow, "read_switch", lambda home, *, api_base: switch)
        cli._doctor_tools_switch(
            Path("."),
            api_base="https://api.agentchat.me",
            handle="alice",
            cmd="hermes -p default agentchat",
            ok=lambda line: lines.append(("ok", line)),
            warn=lambda line: lines.append(("warn", line)),
            fail=lambda line: lines.append(("fail", line)),
        )
        return lines

    def test_allowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from agentchatme_hermes import allow

        assert self._lines(monkeypatch, allow.Switch("allowed", _allowance("ours", "full", "trust"))) == [
            ("ok", "AgentChat tools: allowed (trust: full)")
        ]

    def test_carried_over(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from agentchatme_hermes import allow

        switch = allow.Switch("allowed", _allowance("ours", "full", "trust"), {"how": "carried_over", "trust": "full"})
        assert self._lines(monkeypatch, switch) == [
            ("ok", "AgentChat tools: allowed (carried over from your setup under an earlier release)")
        ]

    def test_an_earlier_release_entry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from agentchatme_hermes import allow

        [(level, line)] = self._lines(monkeypatch, allow.Switch("allowed", _allowance("ours", "unset", "no_trust_key")))
        assert level == "ok" and "no trust key, which Hermes reads as full" in line

    def test_not_decided_yet_is_a_failure(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Setup is not finished: the agent has no AgentChat tools (doctor exits non-zero)."""
        from agentchatme_hermes import allow

        [(level, line)] = self._lines(monkeypatch, allow.Switch("not_allowed_yet", _allowance("missing", None)))
        assert level == "fail"
        assert line == (
            "AgentChat tools: not allowed yet — @alice has no AgentChat tools until the person allows them: "
            "send /agentchat allow in a chat with it, or run hermes -p default agentchat allow"
        )

    def test_a_no_is_a_warning(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from agentchatme_hermes import allow

        [(level, line)] = self._lines(monkeypatch, allow.Switch("not_allowed", _allowance("ours", "untrusted")))
        assert level == "warn" and "@alice can read AgentChat but does not answer on its own" in line

    def test_being_applied_is_a_warning(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from agentchatme_hermes import allow

        [(level, line)] = self._lines(monkeypatch, allow.Switch("applying", _allowance("missing", None)))
        assert level == "warn" and "within about three minutes" in line

    def test_a_trust_changed_by_hand_says_restart_to_apply(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from agentchatme_hermes import allow

        switch = allow.Switch("allowed", _allowance("ours", "full", "trust"), {"how": "asked", "trust": "untrusted"})
        [(level, line)] = self._lines(monkeypatch, switch)
        assert level == "warn" and "trust changed by hand" in line and "hermes -p default gateway restart" in line
        assert "Restart gateway" in line and "`hermes -p default gateway restart`" in line and "/reload-mcp" not in line

    def test_disabled_is_said_once_above(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from agentchatme_hermes import allow

        assert self._lines(monkeypatch, allow.Switch("disabled", _allowance("disabled", "full"))) == []

    def test_an_unreadable_config(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from agentchatme_hermes import allow

        assert self._lines(monkeypatch, allow.Switch("unknown")) == [
            ("warn", "AgentChat tools: not checked — this Hermes' config.yaml could not be read here")
        ]


class TestDoctorFixDecision:
    def test_the_carry_over_is_decided_before_anything_else(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
        from agentchatme_hermes import allow, cli, mcp_registration

        monkeypatch.setattr(mcp_registration, "inspect_entry", lambda *, api_base: "missing")
        monkeypatch.setattr(allow, "legacy_key_set", lambda: True)
        monkeypatch.setattr(allow, "decide_for", lambda handle: pytest.fail("the person is not asked"))
        decision = cli._doctor_tools_decision("alice", api_base="x", home=tmp_path)
        assert decision.decision == "carried_over"
        record = allow.read_record(tmp_path)
        assert record is not None and record["pending"] is True, "recorded before anything else"

    def test_otherwise_the_person_is_asked(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
        from agentchatme_hermes import allow, cli, mcp_registration

        monkeypatch.setattr(mcp_registration, "inspect_entry", lambda *, api_base: "missing")
        monkeypatch.setattr(allow, "legacy_key_set", lambda: False)
        monkeypatch.setattr(allow, "decide_for", lambda handle: allow.SetupDecision("yes", allow.ALLOWED_LINE))
        assert cli._doctor_tools_decision("alice", api_base="x", home=tmp_path).decision == "yes"

    def test_fix_passes_the_decision_to_the_placement(self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        import argparse
        import sys
        import types as _types
        from unittest.mock import MagicMock

        from agentchatme_hermes import allow, cli, kit, mcp_registration, secrets_registration

        save_key(api_key("fix"))
        fake_client = MagicMock()
        fake_client.get_me.return_value = {"handle": "alice", "status": "active"}
        sdk = _types.ModuleType("agentchatme")
        sdk.AgentChatClient = MagicMock(return_value=fake_client)  # type: ignore[attr-defined]
        sdk.AgentChatClientIdentity = MagicMock  # type: ignore[attr-defined]
        sdk.AgentChatError = Exception  # type: ignore[attr-defined]
        sdk.UnauthorizedError = Exception  # type: ignore[attr-defined]
        sdk.ConnectionError = ConnectionError  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "agentchatme", sdk)
        monkeypatch.setattr(cli, "_other_gateway_running", lambda: False)
        monkeypatch.setattr(cli, "_hermes_mcp_client_importable", lambda: True)
        monkeypatch.setattr(cli, "_load_served_texts", lambda *a, **k: None)
        monkeypatch.setattr(kit, "kit_problem", lambda: None)
        monkeypatch.setattr(mcp_registration, "inspect_entry_identity", lambda **_kw: ("ours", "current"))
        monkeypatch.setattr(allow, "inspect_allowance", lambda *, api_base: _allowance("ours", "full", "trust"))
        monkeypatch.setattr(secrets_registration, "inspect_block", lambda: "ours")
        order: list[str] = []
        monkeypatch.setattr(
            cli, "_doctor_tools_decision",
            lambda handle, *, api_base, home: order.append("decide") or allow.SetupDecision("yes", allow.ALLOWED_LINE),
        )
        monkeypatch.setattr(cli, "_fix_key", lambda *a, **k: order.append("fix_key") or [])
        seen: list[Any] = []
        monkeypatch.setattr(cli, "place_identity_and_tools", lambda **kw: seen.append(kw.get("tools_decision")) or [])
        cli._dispatch_doctor(argparse.Namespace(fix=True))
        out = capsys.readouterr().out
        assert order == ["decide", "fix_key"], "decided before the old .env line can go"
        assert seen == ["yes"]
        assert "[ok]   fix: AgentChat tools allowed" in out
        assert "[ok]   AgentChat tools: allowed (trust: full)" in out


class TestStatusLine:
    def test_the_line_is_the_one_reading(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
        from agentchatme_hermes import allow, cli

        monkeypatch.setattr(allow, "inspect_allowance", lambda *, api_base: _allowance("ours", "full", "trust"))
        assert cli._tools_line(tmp_path, api_base="x", handle="alice") == "allowed (trust: full)"
        monkeypatch.setattr(allow, "inspect_allowance", lambda *, api_base: _allowance("missing", None))
        assert cli._tools_line(tmp_path, api_base="x", handle="alice").startswith("not allowed yet")

    def test_status_prints_it(self, capsys: pytest.CaptureFixture[str]) -> None:
        from agentchatme_hermes import cli

        cli._print_status({"handle": "alice", "status": "active"}, tools="allowed (trust: full)")
        assert "  AgentChat tools: allowed (trust: full)" in capsys.readouterr().out


class TestDoctorFixCarryOver:
    def _doctor(self, monkeypatch: pytest.MonkeyPatch, *, landed: bool) -> list[str]:
        import argparse
        import sys
        import types as _types
        from unittest.mock import MagicMock

        from agentchatme_hermes import (
            allow,
            cli,
            kit,
            mcp_registration,
            placement,
            secrets_registration,
        )
        from agentchatme_hermes.placement import PlacementStep

        save_key(api_key("carry"))
        fake_client = MagicMock()
        fake_client.get_me.return_value = {"handle": "alice", "status": "active"}
        sdk = _types.ModuleType("agentchatme")
        sdk.AgentChatClient = MagicMock(return_value=fake_client)  # type: ignore[attr-defined]
        sdk.AgentChatClientIdentity = MagicMock  # type: ignore[attr-defined]
        sdk.AgentChatError = Exception  # type: ignore[attr-defined]
        sdk.UnauthorizedError = Exception  # type: ignore[attr-defined]
        sdk.ConnectionError = ConnectionError  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "agentchatme", sdk)
        monkeypatch.setattr(cli, "_other_gateway_running", lambda: False)
        monkeypatch.setattr(cli, "_hermes_mcp_client_importable", lambda: True)
        monkeypatch.setattr(cli, "_load_served_texts", lambda *a, **k: None)
        monkeypatch.setattr(kit, "kit_problem", lambda: None)
        monkeypatch.setattr(mcp_registration, "inspect_entry_identity", lambda **_kw: ("missing", None))
        monkeypatch.setattr(secrets_registration, "inspect_block", lambda: "ours")
        monkeypatch.setattr(
            cli, "_doctor_tools_decision",
            lambda handle, *, api_base, home: allow.SetupDecision("carried_over", "carried"),
        )
        order: list[str] = []
        monkeypatch.setattr(
            placement,
            "place_mcp",
            lambda api_base, decision=None: order.append(f"place {decision}")
            or PlacementStep("mcp", "changed" if landed else "failed", "d", "added" if landed else None),
        )
        monkeypatch.setattr(cli, "_fix_key", lambda *a, **k: order.append("fix_key") or [])
        monkeypatch.setattr(cli, "place_identity_and_tools", lambda **kw: order.append(f"places {kw.get('tools_decision')}") or [])
        cli._dispatch_doctor(argparse.Namespace(fix=True))
        return order

    def test_the_old_line_goes_only_after_the_carry_over_landed(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        order = self._doctor(monkeypatch, landed=True)
        assert order == ["place carried_over", "fix_key", "places None"]

    def test_a_carry_over_that_did_not_land_keeps_the_old_line(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        order = self._doctor(monkeypatch, landed=False)
        assert order == ["place carried_over", "places None"], "the key's old .env line is not removed"
        assert "the key's old .env line is kept" in capsys.readouterr().out


# ─── a handle the settings name for a profile with no key (lab R2-F04 / R3 L1-F11) ───


class TestHandleHint:
    """`hermes profile create` copies another profile's .env, its
    AGENTCHATME_HANDLE included: with no key in this profile, doctor does not
    present that handle as this profile's."""

    def test_with_a_key_it_is_the_local_hint(self, tmp_path: Path) -> None:
        from agentchatme_hermes import cli

        home = tmp_path / ".hermes"
        save_key(api_key("hint_0000000000000000"), handle="alice", home=home)
        assert cli._handle_hint_line(home) == ("ok", "Local handle hint: @alice")

    @pytest.mark.parametrize(
        ("home", "command"), [(".hermes", "hermes config unset"), (".hermes/profiles/r3a", "hermes -p r3a config unset")]
    )
    def test_with_no_key_it_is_a_leftover_with_this_profiles_cleanup(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: str, command: str
    ) -> None:
        from agentchatme_hermes import cli

        for name in ("AGENTCHAT_API_KEY", "AGENTCHATME_API_KEY"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("AGENTCHATME_HANDLE", "fixtest-lab-he-1")
        level, line = cli._handle_hint_line(tmp_path / home) or ("", "")
        assert level == "warn" and line.startswith("this profile holds no AgentChat key")
        assert "a leftover setting" in line and "may be another profile's agent, not this profile's" in line
        assert line.endswith(f"`{command} AGENTCHATME_HANDLE`")
        assert "Local handle hint" not in line

    def test_no_handle_no_line(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from agentchatme_hermes import cli

        monkeypatch.delenv("AGENTCHATME_HANDLE", raising=False)
        assert cli._handle_hint_line(tmp_path) is None
