"""Workspace guard of the ``windows`` sandbox (integrity labels).

The Low label of the workspace spreads to everything inside it. Stamped on a
user's home folder it made the whole profile writable for Low-integrity
processes and broke installers, so aar must only label new/empty folders or
its own, never system or personal folders, and never pick ``windows``
implicitly. The live class needs real Windows (``AAR_SANDBOX=1`` or ``--live``).
"""

from __future__ import annotations

import json
import os

import pytest

import agent.safety.sandbox as sbmod
from agent.safety import win_integrity as wi

ENV = {
    "SystemDrive": "C:",
    "SystemRoot": "C:\\Windows",
    "ProgramFiles": "C:\\Program Files",
    "ProgramFiles(x86)": "C:\\Program Files (x86)",
    "ProgramData": "C:\\ProgramData",
    "USERPROFILE": "C:\\Users\\Jörg",
    "APPDATA": "C:\\Users\\Jörg\\AppData\\Roaming",
    "LOCALAPPDATA": "C:\\Users\\Jörg\\AppData\\Local",
    "TEMP": "C:\\Users\\Jörg\\AppData\\Local\\Temp",
    "OneDrive": "C:\\Users\\Jörg\\OneDrive",
    "PUBLIC": "C:\\Users\\Public",
}


@pytest.fixture
def protected():
    return wi.protected_folders(ENV, known=["D:\\Daten\\Dokumente"])


class TestProtectedFolders:
    def test_list(self, protected):
        for p in (
            "c:\\windows",
            "c:\\program files",
            "c:\\programdata",
            "c:\\users\\jörg",
            "c:\\users\\jörg\\desktop",
            "c:\\users\\jörg\\documents",
            "c:\\users\\jörg\\downloads",
            "c:\\users\\jörg\\appdata",
            "c:\\users\\jörg\\appdata\\local\\temp",
            "c:\\users\\jörg\\onedrive\\documents",
            "d:\\daten\\dokumente",
        ):
            assert p in protected, p

    @pytest.mark.parametrize(
        "path",
        [
            "C:\\Users\\Jörg",
            "c:/users/jörg/",
            "C:\\Users\\Jörg\\Documents",
            "C:\\Users",  # parent of every profile
            "C:\\",
            "D:\\",
            "\\\\server\\share",
            "C:\\Program Files",
            "D:\\Daten\\Dokumente",  # redirected known folder
            "D:\\Daten",  # its parent
        ],
    )
    def test_refused(self, protected, path):
        assert wi.protected_hit(path, protected)

    @pytest.mark.parametrize(
        "path",
        [
            "C:\\Users\\Jörg\\Documents\\aar-sandbox",
            "C:\\Users\\Jörg\\aar-work",
            "D:\\work\\aar",
            "C:\\Users\\Jörg\\AppData\\Local\\Temp\\pytest-1\\x",
        ],
    )
    def test_allowed(self, protected, path):
        assert wi.protected_hit(path, protected) is None

    def test_repair_targets_parents_first(self):
        targets = wi.repair_targets(ENV)
        assert targets[0] == "c:\\"
        assert "c:\\users" in targets
        assert targets.index("c:\\users\\jörg") < targets.index("c:\\users\\jörg\\documents")


class TestLowLabel:
    @pytest.mark.parametrize(
        ("sddl", "state"),
        [
            ("S:(ML;OICI;NW;;;LW)", "explicit"),
            ("S:AI(ML;OICIID;NW;;;LW)", "inherited"),
            ("S:(ML;;NW;;;ME)", None),
            ("S:", None),
            ("", None),
            (None, None),
        ],
    )
    def test_parse(self, sddl, state):
        assert wi.low_label(sddl) == state


class _Fake:
    def __init__(self, label=None, error=None):
        self.stamped: list[str] = []
        self.label = label
        self.error = error

    def stamp(self, path):
        self.stamped.append(path)
        return self.error

    def current(self, path):
        return self.label


class TestPrepareWorkspace:
    def run(self, path, fake, tmp_path, protected=(), **kw):
        return wi.prepare_workspace(
            str(path),
            protected=list(protected),
            record_file=tmp_path / "record.json",
            stamp=fake.stamp,
            current_label=fake.current,
            **kw,
        )

    def test_new_folder_is_created_stamped_and_recorded(self, tmp_path):
        fake, ws = _Fake(), tmp_path / "new" / "ws"
        assert self.run(ws, fake, tmp_path) is None
        assert ws.is_dir()
        assert fake.stamped == [str(ws)]
        assert wi.recorded_folders(tmp_path / "record.json") == [str(ws)]

    def test_empty_folder_is_stamped(self, tmp_path):
        fake, ws = _Fake(), tmp_path / "ws"
        ws.mkdir()
        assert self.run(ws, fake, tmp_path) is None
        assert fake.stamped == [str(ws)]

    def test_folder_with_files_is_refused(self, tmp_path):
        fake, ws = _Fake(), tmp_path / "ws"
        ws.mkdir()
        (ws / "notes.txt").write_text("x")
        msg = self.run(ws, fake, tmp_path)
        assert msg and "already contains files" in msg
        assert "safety.sandbox.windows.workspace" in msg
        assert fake.stamped == []
        assert not (tmp_path / "record.json").exists()

    def test_folder_with_files_allowed_on_request(self, tmp_path):
        fake, ws = _Fake(), tmp_path / "ws"
        ws.mkdir()
        (ws / "notes.txt").write_text("x")
        assert self.run(ws, fake, tmp_path, allow_existing=True) is None
        assert fake.stamped == [str(ws)]

    def test_protected_folder_is_refused_even_when_allowed(self, tmp_path):
        fake, home = _Fake(), tmp_path / "home"
        home.mkdir()
        msg = self.run(home, fake, tmp_path, protected=[str(home)], allow_existing=True)
        assert msg and "system or personal folder" in msg
        assert fake.stamped == []

    def test_parent_of_protected_folder_is_refused(self, tmp_path):
        fake = _Fake()
        users = tmp_path / "Users"
        (users / "x").mkdir(parents=True)
        msg = self.run(users, fake, tmp_path, protected=[str(users / "x")])
        assert msg and "parent of" in msg
        assert fake.stamped == []

    def test_empty_protected_folder_is_refused(self, tmp_path):
        """An empty Videos folder is still a personal folder."""
        fake, videos = _Fake(), tmp_path / "Videos"
        videos.mkdir()
        assert self.run(videos, fake, tmp_path, protected=[str(videos)])
        assert fake.stamped == []

    def test_recorded_folder_with_files_still_marked_is_left_alone(self, tmp_path):
        fake, ws = _Fake(label="explicit"), tmp_path / "ws"
        assert self.run(ws, _Fake(), tmp_path) is None  # first session creates it
        (ws / "build.log").write_text("x")
        assert self.run(ws, fake, tmp_path) is None
        assert fake.stamped == [], "no second icacls run over the tree"

    def test_recorded_folder_without_label_is_stamped_again(self, tmp_path):
        ws = tmp_path / "ws"
        assert self.run(ws, _Fake(), tmp_path) is None
        (ws / "build.log").write_text("x")
        fake = _Fake(label=None)
        assert self.run(ws, fake, tmp_path) is None
        assert fake.stamped == [str(ws)]
        assert wi.recorded_folders(tmp_path / "record.json") == [str(ws)]

    def test_stamp_failure_is_reported_and_not_recorded(self, tmp_path):
        fake, ws = _Fake(error="Access is denied."), tmp_path / "ws"
        msg = self.run(ws, fake, tmp_path)
        assert msg and "Access is denied." in msg
        assert not (tmp_path / "record.json").exists()

    def test_file_is_refused(self, tmp_path):
        fake, f = _Fake(), tmp_path / "file.txt"
        f.write_text("x")
        assert self.run(f, fake, tmp_path)
        assert fake.stamped == []

    def test_broken_record_file_counts_as_empty(self, tmp_path):
        (tmp_path / "record.json").write_text("{not json")
        assert wi.recorded_folders(tmp_path / "record.json") == []
        (tmp_path / "record.json").write_text(json.dumps({"folders": [1, "C:\\x"]}))
        assert wi.recorded_folders(tmp_path / "record.json") == ["C:\\x"]


class TestRepair:
    def test_outcomes(self, tmp_path):
        a, b, c, d = (tmp_path / n for n in "abcd")
        for p in (a, b, c, d):
            p.mkdir()
        state = {str(a): "explicit", str(b): "inherited", str(c): None, str(d): "explicit"}
        removed = []

        def remove(p):
            removed.append(p)
            return "Access is denied. (5)" if p == str(d) else None

        rows = wi.repair_labels(
            [str(a), str(b), str(c), str(d), str(tmp_path / "gone"), str(a)],
            read=state.get,
            remove=remove,
        )
        assert rows == [
            (str(a), "removed"),
            (str(b), "inherited"),
            (str(c), "ok"),
            (str(d), "error: Access is denied. (5)"),
            (str(tmp_path / "gone"), "missing"),
        ]
        assert removed == [str(a), str(d)]


class TestAutoMode:
    def test_auto_is_local_on_windows(self, monkeypatch):
        monkeypatch.setattr(sbmod, "_IS_WINDOWS", True)
        assert sbmod.resolve_sandbox_mode("auto") == "local"
        assert sbmod.resolve_sandbox_mode("windows") == "windows"

    def test_auto_sandbox_on_windows_is_local(self, monkeypatch):
        from agent.core.config import SafetyConfig
        from agent.tools.execution import _create_sandbox

        monkeypatch.setattr(sbmod, "_IS_WINDOWS", True)
        sb = _create_sandbox(SafetyConfig(sandbox={"mode": "auto"}))
        assert isinstance(sb, sbmod.LocalSandbox)

    def test_config_passes_allow_existing(self):
        from agent.core.config import SafetyConfig
        from agent.tools.execution import _create_sandbox

        sc = SafetyConfig(
            sandbox={"mode": "windows", "windows": {"allow_existing_workspace": True}}
        )
        sb = _create_sandbox(sc)
        assert isinstance(sb, sbmod.WindowsSubprocessSandbox)
        assert sb.allow_existing_workspace is True
        assert SafetyConfig().sandbox.windows.allow_existing_workspace is False


class TestPlan:
    def test_plan_changes_nothing(self, tmp_path):
        ws = tmp_path / "new"
        assert wi.plan_workspace(str(ws), protected=[], record_file=tmp_path / "r.json") == (
            "label",
            None,
        )
        assert not ws.exists()
        action, msg = wi.plan_workspace(
            str(tmp_path), protected=[str(tmp_path)], record_file=tmp_path / "r.json"
        )
        assert action == "refuse" and "system or personal folder" in msg


class TestConfirmFolder:
    """The first permission change is asked through the approval callback."""

    @pytest.fixture
    def setup(self, tmp_path, monkeypatch):
        from agent.core.config import SafetyConfig, ToolConfig
        from agent.core.events import ToolCall
        from agent.safety.permissions import ApprovalResult
        from agent.tools.execution import SANDBOX_FOLDER_APPROVAL, ToolExecutor
        from agent.tools.registry import ToolRegistry
        from agent.tools.schema import SideEffect, ToolSpec

        monkeypatch.setattr(sbmod, "_IS_WINDOWS", True)
        stamped: list[str] = []
        state = {"label": True}

        def plan(path, **kw):
            return ("label", None) if state["label"] else ("ready", None)

        def prepare(path, **kw):
            stamped.append(path)
            state["label"] = False
            return None

        monkeypatch.setattr(wi, "plan_workspace", plan)
        monkeypatch.setattr(wi, "prepare_workspace", prepare)

        ran: list[str] = []

        async def shell(command: str) -> str:
            ran.append(command)
            return "ok"

        def make(answer, confirm=True, callback=True):
            asked: list = []

            async def cb(spec, tc):
                asked.append((spec.name, dict(tc.arguments)))
                return answer

            reg = ToolRegistry()
            for name in ("bash", "read_file"):
                reg.add(
                    ToolSpec(
                        name=name,
                        description=name,
                        handler=shell,
                        side_effects=[SideEffect.EXECUTE],
                        input_schema={
                            "type": "object",
                            "properties": {"command": {"type": "string"}},
                            "required": ["command"],
                        },
                    )
                )
            sc = SafetyConfig(
                require_approval_for_execute=False,
                sandbox={
                    "mode": "windows",
                    "windows": {
                        "workspace": str(tmp_path / "ws"),
                        "confirm_workspace_label": confirm,
                    },
                },
            )
            ex = ToolExecutor(reg, ToolConfig(), sc, approval_callback=cb if callback else None)
            return ex, asked

        def call(name="bash", n=1):
            return ToolCall(tool_name=name, tool_call_id=f"c{n}", arguments={"command": f"x{n}"})

        return {
            "make": make,
            "call": call,
            "ran": ran,
            "stamped": stamped,
            "yes": ApprovalResult.APPROVED,
            "no": ApprovalResult.DENIED,
            "name": SANDBOX_FOLDER_APPROVAL,
            "ws": str(tmp_path / "ws"),
        }

    async def test_asked_once_then_marked(self, setup):
        ex, asked = setup["make"](setup["yes"])
        r1 = (await ex.execute([setup["call"](n=1)]))[0]
        r2 = (await ex.execute([setup["call"](n=2)]))[0]
        assert not r1.is_error and not r2.is_error
        assert [a[0] for a in asked] == [setup["name"]]
        assert asked[0][1]["folder"] == setup["ws"]
        assert "Low integrity" in asked[0][1]["effect"]
        assert setup["stamped"] == [setup["ws"]]
        assert setup["ran"] == ["x1", "x2"]

    async def test_declined_runs_nothing_and_asks_once(self, setup):
        ex, asked = setup["make"](setup["no"])
        r1 = (await ex.execute([setup["call"](n=1)]))[0]
        r2 = (await ex.execute([setup["call"](n=2)]))[0]
        assert r1.is_error and "declined" in r1.output
        assert r2.is_error
        assert len(asked) == 1
        assert setup["stamped"] == [] and setup["ran"] == []

    async def test_no_question_when_switched_off(self, setup):
        ex, asked = setup["make"](setup["no"], confirm=False)
        r = (await ex.execute([setup["call"]()]))[0]
        assert not r.is_error and asked == []
        assert setup["ran"] == ["x1"]

    async def test_no_callback_means_no(self, setup):
        ex, _ = setup["make"](setup["yes"], callback=False)
        r = (await ex.execute([setup["call"]()]))[0]
        assert r.is_error and "declined" in r.output
        assert setup["stamped"] == []

    async def test_other_tools_are_not_asked(self, setup):
        ex, asked = setup["make"](setup["no"])
        r = (await ex.execute([setup["call"]("read_file")]))[0]
        assert not r.is_error and asked == []


# ---------------------------------------------------------------------------
# Real Windows — Windows Sandbox (AAR_SANDBOX=1) or --live only
# ---------------------------------------------------------------------------


@pytest.fixture
def windows_live(request):
    if os.name != "nt":
        pytest.skip("real integrity labels: Windows only")
    if os.environ.get("AAR_SANDBOX") != "1" and not request.config.getoption("--live"):
        pytest.skip("changes folder labels: set AAR_SANDBOX=1 (Windows Sandbox) or pass --live")


@pytest.mark.usefixtures("windows_live")
class TestLabelsLive:
    def test_stamp_spreads_and_repair_removes_it(self, tmp_path):
        ws = tmp_path / "ws"
        assert (
            wi.prepare_workspace(str(ws), protected=[], record_file=tmp_path / "rec.json") is None
        )
        sub = ws / "sub"
        sub.mkdir()
        (sub / "f.txt").write_text("x")
        assert wi.low_label(wi.label_sddl(str(ws))) == "explicit"
        assert wi.low_label(wi.label_sddl(str(sub))) == "inherited"
        assert wi.low_label(wi.label_sddl(str(sub / "f.txt"))) == "inherited"

        assert wi.repair_labels([str(sub)]) == [(str(sub), "inherited")]
        assert wi.repair_labels([str(ws)]) == [(str(ws), "removed")]
        for p in (ws, sub, sub / "f.txt"):
            assert wi.low_label(wi.label_sddl(str(p))) is None, p

    def test_real_home_folder_is_refused(self, tmp_path):
        home = os.environ["USERPROFILE"]
        before = wi.label_sddl(home)
        msg = wi.prepare_workspace(home, record_file=tmp_path / "rec.json")
        assert msg and "system or personal folder" in msg
        assert wi.label_sddl(home) == before
        docs = os.path.join(home, "Documents")
        assert wi.prepare_workspace(docs, record_file=tmp_path / "rec.json")

    def test_known_folders_are_found(self):
        known = [os.path.normcase(p) for p in wi.known_folder_paths()]
        assert os.path.normcase(os.path.join(os.environ["USERPROFILE"], "Desktop")) in known

    async def test_widget_default_cwd_home_blocks_commands(self, monkeypatch):
        """The reported accident: mode windows, no workspace, started in the home folder."""
        home = os.environ["USERPROFILE"]
        before = wi.label_sddl(home)
        monkeypatch.chdir(home)
        sb = sbmod.WindowsSubprocessSandbox()
        try:
            r = await sb.execute("echo hi", timeout=30)
        finally:
            await sb.close()
        assert r.exit_code == 1
        assert "not changing the permissions" in r.stderr
        assert wi.label_sddl(home) == before
