from __future__ import annotations

import json
import os
import shutil
import stat
import zipfile
from pathlib import Path

import pytest

from brain.plugins.generations import GenerationError, GenerationStore
from brain.plugins.staging import StagingError, StagingStore
from brain.plugins.package import (
    PackageLimits,
    PackageSecurityError,
    import_package,
    inspect_package,
    sanitize_html,
    sanitize_svg,
)


def _write(root: Path, name: str, data: bytes = b"ok") -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _zip(path: Path, entries: list[tuple[str, bytes]]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return path


def test_directory_import_is_private_atomic_and_digest_is_stable(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _write(source, "qmx-plugin.yaml", b"id: demo\n")
    _write(source, "runtime/tool.py", b"print('ok')\n")
    expected = inspect_package(source)

    destination = tmp_path / "imported"
    imported = import_package(source, destination)

    assert imported.digest == expected.digest
    assert imported.total_bytes == expected.total_bytes
    assert imported.files == expected.files
    assert (destination / "runtime/tool.py").read_bytes() == b"print('ok')\n"
    assert stat.S_IMODE(destination.stat().st_mode) == 0o700
    for item in destination.rglob("*"):
        assert stat.S_IMODE(item.stat().st_mode) == (0o700 if item.is_dir() else 0o600)
    assert not list(tmp_path.glob(".import-*"))
    with pytest.raises(PackageSecurityError):
        import_package(source, destination)


def test_directory_digest_tracks_paths_and_content(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _write(source, "a.txt", b"a")
    first = inspect_package(source).digest
    _write(source, "a.txt", b"b")
    assert inspect_package(source).digest != first
    _write(source, "b.txt", b"b")
    assert inspect_package(source).digest != first


def test_directory_rejects_symlink_files_directories_and_root(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _write(source, "real.txt", b"safe")
    (source / "link.txt").symlink_to(source / "real.txt")
    with pytest.raises(PackageSecurityError, match="symlink"):
        import_package(source, tmp_path / "out")

    (source / "link.txt").unlink()
    outside = tmp_path / "outside"
    outside.mkdir()
    (source / "linked-dir").symlink_to(outside, target_is_directory=True)
    with pytest.raises(PackageSecurityError, match="symlink"):
        inspect_package(source)

    root_link = tmp_path / "root-link"
    root_link.symlink_to(source, target_is_directory=True)
    with pytest.raises(PackageSecurityError, match="symlink"):
        inspect_package(root_link)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFO")
def test_directory_rejects_special_files(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    os.mkfifo(source / "pipe")
    with pytest.raises(PackageSecurityError, match="special"):
        inspect_package(source)


def test_zip_import_normalizes_safe_entries_and_checks_crc(tmp_path: Path) -> None:
    archive = _zip(tmp_path / "safe.zip", [("demo/a.txt", b"a"), ("demo/sub/b.txt", b"b")])
    out = tmp_path / "out"
    result = import_package(archive, out)
    assert (out / "demo/a.txt").read_bytes() == b"a"
    assert len(result.files) == 2


@pytest.mark.parametrize(
    "name",
    [
        "../escape.txt",
        "demo/../../escape.txt",
        "/absolute.txt",
        "//server/share.txt",
        "C:/windows.txt",
        "demo\\escape.txt",
        "demo//double.txt",
        "demo/./dot.txt",
        "demo/\x00nul.txt",
    ],
)
def test_zip_rejects_unsafe_paths(tmp_path: Path, name: str) -> None:
    if "\x00" in name:
        archive = _zip(tmp_path / "bad.zip", [(name.replace("\x00", "x"), b"x")])
        archive.write_bytes(archive.read_bytes().replace(b"demo/xnul.txt", name.encode()))
    else:
        archive = _zip(tmp_path / "bad.zip", [(name, b"x")])
    with pytest.raises(PackageSecurityError):
        import_package(archive, tmp_path / "out")
    assert not (tmp_path / "out").exists()
    assert not (tmp_path / "escape.txt").exists()


@pytest.mark.filterwarnings("ignore:Duplicate name:UserWarning")
def test_zip_rejects_duplicates_case_collisions_and_file_directory_collisions(tmp_path: Path) -> None:
    for index, entries in enumerate(
        [
            [("a.txt", b"1"), ("a.txt", b"2")],
            [("A.txt", b"1"), ("a.txt", b"2")],
            [("demo", b"file"), ("demo/a.txt", b"child")],
        ]
    ):
        archive = _zip(tmp_path / f"bad-{index}.zip", entries)
        with pytest.raises(PackageSecurityError, match="collision"):
            import_package(archive, tmp_path / f"out-{index}")


def test_zip_rejects_directory_case_and_file_directory_collisions(tmp_path: Path) -> None:
    for index, entries in enumerate(
        [
            [("A/", b""), ("a", b"file")],
            [("demo", b"file"), ("demo/", b"")],
        ]
    ):
        archive = tmp_path / f"directory-collision-{index}.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            for name, data in entries:
                zf.writestr(name, data)
        with pytest.raises(PackageSecurityError, match="collision"):
            import_package(archive, tmp_path / f"directory-out-{index}")


def test_directory_entry_limit_counts_empty_directories(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    for index in range(3):
        (source / f"empty-{index}").mkdir()
    with pytest.raises(PackageSecurityError, match="entry count"):
        inspect_package(source, limits=PackageLimits(max_entries=2))


def test_zip_rejects_symlink_and_special_entries(tmp_path: Path) -> None:
    archive = tmp_path / "links.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        symlink = zipfile.ZipInfo("link")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(symlink, "../outside")
        fifo = zipfile.ZipInfo("fifo")
        fifo.create_system = 3
        fifo.external_attr = (stat.S_IFIFO | 0o600) << 16
        zf.writestr(fifo, b"")
    with pytest.raises(PackageSecurityError, match="symlink|special"):
        import_package(archive, tmp_path / "out")


def test_zip_import_accepts_explicit_parent_directories(tmp_path: Path) -> None:
    archive = tmp_path / "directories.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("demo/", b"")
        zf.writestr("demo/sub/", b"")
        zf.writestr("demo/sub/a.txt", b"a")
    result = import_package(archive, tmp_path / "out")
    assert result.file_count == 1


@pytest.mark.parametrize(
    ("limits", "entries"),
    [
        (PackageLimits(max_entries=1), [("a", b"a"), ("b", b"b")]),
        (PackageLimits(max_path_depth=1), [("a/b", b"b")]),
        (PackageLimits(max_path_length=3), [("long", b"b")]),
        (PackageLimits(max_file_bytes=2), [("a", b"abc")]),
        (PackageLimits(max_total_bytes=2), [("a", b"ab"), ("b", b"c")]),
        (PackageLimits(max_archive_bytes=4), [("a", b"a" * 100)]),
        (PackageLimits(max_compression_ratio=2), [("a", b"a" * 1000)]),
    ],
)
def test_zip_enforces_limits(
    tmp_path: Path, limits: PackageLimits, entries: list[tuple[str, bytes]]
) -> None:
    archive = _zip(tmp_path / "limited.zip", entries)
    with pytest.raises(PackageSecurityError):
        import_package(archive, tmp_path / "out", limits=limits)
    assert not (tmp_path / "out").exists()


def test_import_failure_removes_partial_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "source"
    _write(source, "a.txt", b"a")
    _write(source, "b.txt", b"b")

    def fail_replace(*args: object) -> None:
        raise OSError("injected rename failure")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="injected"):
        import_package(source, tmp_path / "out")
    assert not (tmp_path / "out").exists()
    assert not list(tmp_path.glob(".import-*"))


def test_sanitize_svg_accepts_static_subset() -> None:
    raw = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><title>Hi</title><path id="p" d="M0 0L10 10" fill="red"/><use href="#p"/></svg>'
    clean = sanitize_svg(raw)
    assert "<path" in clean
    assert "<use" in clean
    assert "script" not in clean


@pytest.mark.parametrize(
    "raw",
    [
        '<svg><script>alert(1)</script></svg>',
        '<svg><image href="https://evil.test/x.png"/></svg>',
        '<svg><image href="file:///etc/passwd"/></svg>',
        '<svg><path onload="alert(1)"/></svg>',
        '<svg><foreignObject><div>bad</div></foreignObject></svg>',
        '<svg><a href="javascript:alert(1)"><text>x</text></a></svg>',
        '<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///etc/passwd">]><svg>&x;</svg>',
        '<svg><style>@import "https://evil.test";</style></svg>',
        '<svg><path style="fill:url(https://evil.test/x)"/></svg>',
    ],
)
def test_sanitize_svg_rejects_active_or_external_content(raw: str) -> None:
    with pytest.raises(PackageSecurityError):
        sanitize_svg(raw)


def test_sanitize_svg_enforces_size_limit() -> None:
    with pytest.raises(PackageSecurityError, match="large|size"):
        sanitize_svg('<svg><text>' + "x" * 200 + "</text></svg>", max_bytes=100)


def test_sanitize_html_accepts_static_subset() -> None:
    raw = '<div class="card"><h2>Hello</h2><p>World &amp; all</p><br><span title="x">!</span></div>'
    clean = sanitize_html(raw)
    assert clean == raw


@pytest.mark.parametrize(
    "raw",
    [
        '<script>alert(1)</script>',
        '<iframe src="https://evil.test"></iframe>',
        '<img src="https://evil.test/x.png">',
        '<div onclick="alert(1)">x</div>',
        '<a href="javascript:alert(1)">x</a>',
        '<a href="https://evil.test">x</a>',
        '<svg><script>alert(1)</script></svg>',
        '<style>body{background:url(https://evil.test)}</style>',
        '<div style="background:url(https://evil.test)">x</div>',
        '<object data="x"></object>',
        '<meta http-equiv="refresh" content="0;url=https://evil.test">',
        '<!--[if IE]><script>alert(1)</script><![endif]-->',
    ],
)
def test_sanitize_html_rejects_active_or_external_content(raw: str) -> None:
    with pytest.raises(PackageSecurityError):
        sanitize_html(raw)


def test_sanitize_html_rejects_unknown_tags_and_controls() -> None:
    with pytest.raises(PackageSecurityError):
        sanitize_html("<custom-element>x</custom-element>")
    with pytest.raises(PackageSecurityError):
        sanitize_html("<p>\x00</p>")


def _package(tmp_path: Path, name: str, content: bytes) -> Path:
    source = tmp_path / name
    _write(source, "qmx-plugin.yaml", content)
    return source


def test_generations_install_switch_retain_and_rollback(tmp_path: Path) -> None:
    store = GenerationStore(tmp_path / "plugins", "demo")
    first = store.install(_package(tmp_path, "one", b"version: one"))
    assert store.current().digest == first.digest
    assert (first.path / "qmx-plugin.yaml").read_bytes() == b"version: one"

    second = store.install(_package(tmp_path, "two", b"version: two"))
    assert store.current().digest == second.digest
    assert store.current().previous_digest == first.digest
    assert first.path.is_dir() and second.path.is_dir()
    assert {item.name for item in second.path.parent.iterdir() if item.is_dir()} == {
        first.digest[:12], second.digest[:12]
    }

    rolled_back = store.rollback()
    assert rolled_back.digest == first.digest
    assert store.current().digest == first.digest
    assert store.current().previous_digest == second.digest
    assert (rolled_back.path / "qmx-plugin.yaml").read_bytes() == b"version: one"


def test_generations_keep_only_current_and_one_previous(tmp_path: Path) -> None:
    store = GenerationStore(tmp_path / "plugins", "demo")
    generations = [store.install(_package(tmp_path, f"pkg-{i}", f"version: {i}".encode())) for i in range(3)]
    assert not generations[0].path.exists()
    assert generations[1].path.is_dir() and generations[2].path.is_dir()
    assert len(store.list_generations()) == 2


def test_generations_identical_install_is_idempotent_and_tamper_is_detected(tmp_path: Path) -> None:
    store = GenerationStore(tmp_path / "plugins", "demo")
    source = _package(tmp_path, "pkg", b"version: one")
    first = store.install(source)
    second = store.install(source)
    assert first.digest == second.digest
    assert len(store.list_generations()) == 1

    (first.path / "qmx-plugin.yaml").write_bytes(b"tampered")
    with pytest.raises(GenerationError, match="integrity|digest"):
        store.current()
    with pytest.raises(GenerationError, match="integrity|digest"):
        store.install(source)


def test_generations_switch_failure_keeps_previous_current(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = GenerationStore(tmp_path / "plugins", "demo")
    first = store.install(_package(tmp_path, "one", b"one"))
    source = _package(tmp_path, "two", b"two")
    real_replace = os.replace

    def fail_current_switch(src: object, dst: object) -> None:
        if Path(dst).name == "current.json":
            raise OSError("injected switch failure")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_current_switch)
    with pytest.raises(OSError, match="injected switch"):
        store.install(source)
    assert store.current().digest == first.digest
    assert not list(tmp_path.glob("plugins/demo/.current-*"))


def test_generations_rollback_without_previous_fails_closed(tmp_path: Path) -> None:
    store = GenerationStore(tmp_path / "plugins", "demo")
    store.install(_package(tmp_path, "pkg", b"one"))
    with pytest.raises(GenerationError, match="previous"):
        store.rollback()


def test_generations_startup_repair_removes_orphans_but_preserves_rollback(tmp_path: Path) -> None:
    store = GenerationStore(tmp_path / "plugins", "demo")
    first = store.install(_package(tmp_path, "one", b"one"))
    second = store.install(_package(tmp_path, "two", b"two"))
    orphan = store.generations_dir / ("f" * 12)
    orphan.mkdir()
    (orphan / "partial").write_text("partial")
    temporary = store.generations_dir / ".import-interrupted"
    temporary.mkdir()
    (store.plugin_dir / ".current-interrupted").write_text("partial")

    restarted = GenerationStore(tmp_path / "plugins", "demo")
    report = restarted.repair_orphans()
    assert restarted.current().digest == second.digest
    assert first.path.is_dir() and second.path.is_dir()
    assert not orphan.exists() and not temporary.exists()
    assert not (store.plugin_dir / ".current-interrupted").exists()
    assert set(report.removed) <= {orphan.name, temporary.name, ".current-interrupted"}


def test_generations_missing_current_generation_is_not_auto_activated(tmp_path: Path) -> None:
    store = GenerationStore(tmp_path / "plugins", "demo")
    generation = store.install(_package(tmp_path, "pkg", b"one"))
    (store.plugin_dir / "current.json").write_text('{"digest":"broken"}')
    orphan = store.generations_dir / ("e" * 12)
    orphan.mkdir()
    restarted = GenerationStore(tmp_path / "plugins", "demo")
    with pytest.raises(GenerationError):
        restarted.current()
    assert generation.path.exists()
    assert orphan.exists()


def test_generations_rejects_path_like_plugin_ids(tmp_path: Path) -> None:
    for plugin_id in ["../escape", "demo/child", "Demo", "a"]:
        with pytest.raises(ValueError):
            GenerationStore(tmp_path / "plugins", plugin_id)


def _staging_store(tmp_path: Path, **kwargs: object) -> StagingStore:
    return StagingStore(tmp_path / "staging", **kwargs)


def _prepare(store: StagingStore, tmp_path: Path, *, name: str = "pkg", content: bytes = b"one"):
    source = _package(tmp_path, name, content)
    return store.prepare(
        source,
        plugin_id="demo",
        permissions={"allow_network": False, "allowed_domains": []},
        host_version="2.4.0",
        owner="local-user",
    )


def _commit(preparation, store: StagingStore, generations: GenerationStore, **overrides: object):
    arguments = {
        "digest": preparation.record.digest,
        "permissions": preparation.record.permissions,
        "host_version": preparation.record.host_version,
        "owner": preparation.record.owner,
    }
    arguments.update(overrides)
    return store.commit(
        preparation.record.staging_id,
        preparation.challenge,
        generations=generations,
        **arguments,
    )


def test_staging_binds_all_approval_fields_and_commits_once(tmp_path: Path) -> None:
    staging = _staging_store(tmp_path)
    generations = GenerationStore(tmp_path / "plugins", "demo")
    prepared = _prepare(staging, tmp_path)
    record = prepared.record
    assert record.staging_id.startswith("stg_")
    assert record.digest == inspect_package(tmp_path / "pkg").digest
    assert record.permissions == {"allow_network": False, "allowed_domains": []}
    assert record.host_version == "2.4.0" and record.owner == "local-user"
    assert stat.S_IMODE(record.path.stat().st_mode) == 0o700
    assert stat.S_IMODE((record.path / "record.json").stat().st_mode) == 0o600
    assert stat.S_IMODE((staging.root / ".staging-key").stat().st_mode) == 0o600

    committed = _commit(prepared, staging, generations)
    assert committed.digest == record.digest
    assert generations.current().digest == record.digest
    with pytest.raises(StagingError, match="consumed|replay"):
        _commit(prepared, staging, generations)


@pytest.mark.parametrize(
    "overrides",
    [
        {"digest": "0" * 64},
        {"permissions": {"allow_network": True}},
        {"host_version": "9.9.9"},
        {"owner": "another-user"},
    ],
)
def test_staging_rejects_tampered_commit_binding(
    tmp_path: Path, overrides: dict[str, object]
) -> None:
    staging = _staging_store(tmp_path)
    generations = GenerationStore(tmp_path / "plugins", "demo")
    prepared = _prepare(staging, tmp_path)
    with pytest.raises(StagingError, match="binding|digest|permissions|host|owner"):
        _commit(prepared, staging, generations, **overrides)
    assert generations.current() is None
    assert _commit(prepared, staging, generations).digest == prepared.record.digest


def test_staging_rejects_wrong_and_replayed_challenge(tmp_path: Path) -> None:
    staging = _staging_store(tmp_path)
    generations = GenerationStore(tmp_path / "plugins", "demo")
    prepared = _prepare(staging, tmp_path)
    with pytest.raises(StagingError, match="challenge"):
        staging.commit(
            prepared.record.staging_id,
            "wrong",
            generations=generations,
            digest=prepared.record.digest,
            permissions=prepared.record.permissions,
            host_version=prepared.record.host_version,
            owner=prepared.record.owner,
        )
    _commit(prepared, staging, generations)
    with pytest.raises(StagingError):
        _commit(prepared, staging, generations)


def test_staging_expiry_is_enforced_and_cleanup_removes_expired(tmp_path: Path) -> None:
    now = [1000.0]
    staging = _staging_store(tmp_path, clock=lambda: now[0], ttl_seconds=10)
    prepared = _prepare(staging, tmp_path)
    now[0] += 11
    generations = GenerationStore(tmp_path / "plugins", "demo")
    with pytest.raises(StagingError, match="expired"):
        _commit(prepared, staging, generations)
    assert staging.cleanup() == (prepared.record.staging_id,)
    assert not prepared.record.path.exists()
    assert staging.get(prepared.record.staging_id) is None


def test_staging_quota_evicts_oldest_and_rejects_oversize(tmp_path: Path) -> None:
    now = [1000.0]
    staging = _staging_store(
        tmp_path, clock=lambda: now[0], max_staged_bytes=10, max_staging_entries=2
    )
    first = _prepare(staging, tmp_path, name="one", content=b"12345")
    now[0] += 1
    second = _prepare(staging, tmp_path, name="two", content=b"67890")
    assert staging.get(first.record.staging_id) is not None
    now[0] += 1
    third = _prepare(staging, tmp_path, name="three", content=b"abcde")
    assert staging.get(first.record.staging_id) is None
    assert staging.get(second.record.staging_id) is not None
    assert staging.get(third.record.staging_id) is not None
    with pytest.raises(StagingError, match="quota|size"):
        _prepare(staging, tmp_path, name="large", content=b"x" * 11)


def test_staging_rejects_record_and_package_tampering(tmp_path: Path) -> None:
    staging = _staging_store(tmp_path)
    generations = GenerationStore(tmp_path / "plugins", "demo")
    prepared = _prepare(staging, tmp_path)
    record_path = prepared.record.path / "record.json"
    raw = json.loads(record_path.read_text())
    raw["record"]["permissions"]["allow_network"] = True
    record_path.write_text(json.dumps(raw))
    with pytest.raises(StagingError, match="integrity|binding|record"):
        _commit(prepared, staging, generations)
    shutil.rmtree(prepared.record.path)

    other = _prepare(staging, tmp_path, name="other")
    (other.record.path / "package/qmx-plugin.yaml").write_bytes(b"tampered")
    with pytest.raises(StagingError, match="integrity|digest"):
        _commit(other, staging, generations)


def test_staging_rejects_malformed_record_without_leaking_key_error(tmp_path: Path) -> None:
    staging = _staging_store(tmp_path)
    prepared = _prepare(staging, tmp_path)
    record_path = prepared.record.path / "record.json"
    raw = json.loads(record_path.read_text())
    del raw["record"]["digest"]
    record_path.write_text(json.dumps(raw))
    with pytest.raises(StagingError, match="malformed|binding"):
        staging.get(prepared.record.staging_id)


def test_staging_failed_commit_burns_challenge_and_does_not_activate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    staging = _staging_store(tmp_path)
    generations = GenerationStore(tmp_path / "plugins", "demo")
    prepared = _prepare(staging, tmp_path)

    def fail_install(*args: object, **kwargs: object) -> None:
        raise OSError("injected generation failure")

    monkeypatch.setattr(generations, "install", fail_install)
    with pytest.raises(OSError, match="injected"):
        _commit(prepared, staging, generations)
    assert generations.current() is None
    with pytest.raises(StagingError, match="consumed|replay"):
        _commit(prepared, staging, generations)


def test_staging_restart_preserves_pending_record_and_cleans_consumed(tmp_path: Path) -> None:
    staging = _staging_store(tmp_path)
    generations = GenerationStore(tmp_path / "plugins", "demo")
    prepared = _prepare(staging, tmp_path)
    restarted = _staging_store(tmp_path)
    assert restarted.get(prepared.record.staging_id).digest == prepared.record.digest
    _commit(prepared, restarted, generations)
    assert restarted.cleanup() == (prepared.record.staging_id,)
    assert not prepared.record.path.exists()


def test_generations_restore_exact_prior_pointer_after_failed_update(tmp_path: Path) -> None:
    store = GenerationStore(tmp_path / "plugins", "demo")
    store.install(_package(tmp_path, "one", b"one"))
    second = store.install(_package(tmp_path, "two", b"two"))
    prior = store.current()
    assert prior is not None and prior.generation.digest == second.digest
    assert prior.previous_digest is not None

    store.install(_package(tmp_path, "three", b"three"), repair=False)
    restored = store.restore(prior)
    current = store.current()

    assert restored.digest == second.digest
    assert current is not None
    assert current.generation.digest == second.digest
    assert current.previous_digest == prior.previous_digest
    assert current.activated_at == prior.activated_at
    assert len(store.list_generations()) == 2


