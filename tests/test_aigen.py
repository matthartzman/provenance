

def test_generate_reports_how_many_were_saved_when_it_stops(tmp_path):
    import pytest

    from provenance.aigen import OllamaError, generate

    calls = []

    def complete(prompt):
        calls.append(1)
        if len(calls) == 3:
            raise OllamaError("timed out.")
        return " ".join(["word"] * 200)

    with pytest.raises(OllamaError, match="Stopped after 2 of 5 samples"):
        generate(tmp_path, 5, complete, "m")
    assert len(list(tmp_path.glob("gen-*.txt"))) == 2
    assert len((tmp_path / "manifest.csv").read_text().splitlines()) == 3
