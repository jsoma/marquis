import laceleaf
import laceleaf_tools

from marquis.actions import derived_layer
from marquis.actions.assets import extract_fields as extract
from marquis.actions.helpers import geocode_cache_name, parse_fields
from marquis.cli import _action_model
from test_greenfield_backend import _make_wav


def test_cli_action_model():
    for spec in (None, "", " ", "test", "google:", ":"):
        assert _action_model(spec) is None
    for prefix in ("openai-chat", "openai-responses", "openai"):
        assert _action_model(f"{prefix}:gpt-4o") == "openai/gpt-4o"
    assert _action_model("google:gemini-3.5-flash-lite") == "gemini/gemini-3.5-flash-lite"
    assert _action_model("anthropic:claude") == "anthropic/claude"


def test_field_aliases_and_layer_names():
    assert parse_fields("codes:list, amounts:list[number], counts:int[]") == {
        "codes": "list[str]", "amounts": "list[float]", "counts": "list[float]",
    }
    for kind in ("array", "list[string]", "str[]"):
        assert parse_fields([{"name": "codes", "type": kind}]) == {"codes": {"type": "list[str]"}}
        assert parse_fields({"codes": kind}) == {"codes": "list[str]"}
    assert geocode_cache_name(" Photon ") == geocode_cache_name("photon")
    layer = derived_layer("classify", {"source_table": "sales", "table": "tags", "field": "sector"})
    assert layer["columns"] == ["sector", "sector_reason"]


def test_transcript_selection_retains_late_segment(tmp_path):
    b = laceleaf.open(tmp_path / "b", create=True)
    b.add_files("files", [_make_wav(tmp_path / f"{name}.wav", duration_s=6, freq_hz=freq)
                          for name, freq in (("north", 330), ("south", 440))])

    def asr(path):
        return [{"text": "Opening remarks", "t0": 0.0, "t1": 1.0},
                {"text": "Meeting adjourned", "t0": 4.0, "t1": 5.0}]

    def model(system_prompt, user_content):
        assert user_content.count("Opening remarks") == user_content.count("Meeting adjourned") == 1
        return {"found": [{"field": "closing", "quote": "Meeting adjourned", "value": "Meeting adjourned"}]}

    laceleaf_tools.register_transcriber("p2asr", asr, version="1")
    laceleaf_tools.register_extractor("p2ext", model, version="1")
    try:
        b["files"].run(laceleaf_tools.transcribe_audio(engine="p2asr"), into="transcripts")
        params = dict(source_table="transcripts", fields=["closing"], table="minutes", engine="p2ext")
        assert derived_layer("extract_fields", params) is None
        assert extract.run(b, params)["rows"] == 2
        cites = [b.read(ref).chain()[-1] for (ref,) in b.sql("select cite from minutes_evidence").fetchall()]
        assert sorted((c.found_in, c.t0, c.t1) for c in cites) == [("north.wav", 4, 5), ("south.wav", 4, 5)]
        empty = extract.run(b, dict(params, files=["absent.wav"]))
        assert empty["rows"] == 0 and "No matching transcript" in empty["message"]
        visual = extract.run(b, dict(params, source_table="", input_mode="pdf"))
        assert visual["rows"] == 0 and "transcribe" in visual["message"]
    finally:
        laceleaf_tools.unregister_extractor("p2ext")
        laceleaf_tools.unregister_transcriber("p2asr")
        b.close()


def test_cli_model_fallbacks_and_overrides(monkeypatch):
    from marquis import cli

    calls = []

    def capture(project, **kwargs):
        calls.append(kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "ShellRuntime", capture)
    for var in ("MARQUIS_EXTRACT_MODEL", "MARQUIS_OCR_MODEL"):
        monkeypatch.delenv(var, raising=False)
    cli.main(["--model", "test"])
    assert calls[-1]["extract_model"] is None and calls[-1]["ocr_model"] is None
    cli.main(["--model", "google:gemini-test"])
    assert calls[-1]["extract_model"] == calls[-1]["ocr_model"] == "gemini/gemini-test"
    monkeypatch.setenv("MARQUIS_OCR_MODEL", "rapidocr")
    cli.main(["--model", "google:gemini-test", "--extract-model", "other/model"])
    assert calls[-1]["extract_model"] == "other/model"
    assert calls[-1]["ocr_model"] == "rapidocr"
