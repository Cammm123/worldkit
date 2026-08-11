from worldkit import cli


def test_zoom_is_not_defaulted_per_source(monkeypatch, tmp_path):
    """Each provider derives its own zoom; the CLI must not pre-empt it."""
    captured = {}

    def fake_fetch_imagery(bundle, **kwargs):
        captured.update(kwargs)
        return {
            "tiles": 1,
            "provider": "fake",
            "zoom": 18,
            "meters_per_pixel": 0.488,
            "bytes": 1,
        }

    _run_fetch(monkeypatch, tmp_path, fake_fetch_imagery, ["--imagery-source", "naip"])
    assert captured["zoom"] is None
    assert captured["source"] == "naip"


def test_explicit_zoom_is_forwarded(monkeypatch, tmp_path):
    captured = {}

    def fake_fetch_imagery(bundle, **kwargs):
        captured.update(kwargs)
        return {
            "tiles": 1,
            "provider": "fake",
            "zoom": 20,
            "meters_per_pixel": 0.1,
            "bytes": 1,
        }

    _run_fetch(
        monkeypatch, tmp_path, fake_fetch_imagery, ["--zoom", "20"]
    )
    assert captured["zoom"] == 20


def test_county_service_id_is_forwarded(monkeypatch, tmp_path):
    captured = {}

    def fake_fetch_imagery(bundle, **kwargs):
        captured.update(kwargs)
        return {
            "tiles": 1,
            "provider": "Kern County 2016 aerial imagery",
            "zoom": 19,
            "meters_per_pixel": 0.244,
            "bytes": 1,
        }

    _run_fetch(
        monkeypatch,
        tmp_path,
        fake_fetch_imagery,
        ["--imagery-source", "county", "--county-service", "kern-2016"],
    )
    assert captured["source"] == "county"
    assert captured["service_id"] == "kern-2016"


def test_unstated_rights_are_reported_to_stderr(monkeypatch, tmp_path, capsys):
    def fake_fetch_imagery(bundle, **kwargs):
        return {
            "tiles": 1,
            "provider": "Kern County 2016 aerial imagery",
            "zoom": 19,
            "meters_per_pixel": 0.244,
            "bytes": 1,
            "redistributable": False,
            "rights_note": "Confirm terms with Kern County GIS.",
        }

    _run_fetch(
        monkeypatch, tmp_path, fake_fetch_imagery, ["--imagery-source", "county"]
    )
    assert "Confirm terms with Kern County GIS." in capsys.readouterr().err


def _run_fetch(monkeypatch, tmp_path, fake_fetch_imagery, extra_args):
    import worldkit.imagery.pipeline as pipeline

    monkeypatch.setattr(pipeline, "fetch_imagery", fake_fetch_imagery)
    monkeypatch.setattr(cli, "fetch_osm", lambda bbox: {})
    monkeypatch.setattr(cli, "write_preview", lambda bundle: None)
    argv = [
        "fetch",
        "Test Area",
        "--bbox",
        "-117.968,35.122,-117.967,35.123",
        "--out",
        str(tmp_path / "bundle"),
        *extra_args,
    ]
    assert cli.main(argv) == 0
