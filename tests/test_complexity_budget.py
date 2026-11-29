from tools import check_code_quality
from tools.check_code_quality import release_failures


def test_release_budget_boundaries():
    sizes = {f"module{i}": 800 for i in range(28)} | {"last": 550}  # 22,950 lines
    assert release_failures(sizes) == []
    assert len(release_failures({**sizes, "last": 551})) == 1
    assert len(release_failures({**sizes, "module0": 801, "last": 549})) == 1


def test_a_change_may_not_add_more_app_lines_than_it_removes():
    assert release_failures({}, additions=40, deletions=40) == []
    assert len(release_failures({}, additions=1, deletions=0)) == 1
    assert len(release_failures({}, additions=151, deletions=150)) == 1


def test_app_sources_can_read_a_public_export_without_git(tmp_path, monkeypatch):
    monkeypatch.setattr(check_code_quality, "ROOT", tmp_path)
    source = tmp_path / "metis_lite" / "app.py"
    asset = tmp_path / "metis_lite" / "web" / "app.css"
    asset.parent.mkdir(parents=True)
    source.write_bytes(b'"""App module."""\n')
    asset.write_bytes(b"body {}\n")
    (source.parent / "data.json").write_bytes(b"{}\n")
    (tmp_path / "check.py").write_bytes(b"pass\n")

    assert dict(check_code_quality.app_sources("worktree")) == {
        "metis_lite/app.py": source.read_bytes(),
        "metis_lite/web/app.css": asset.read_bytes(),
    }
