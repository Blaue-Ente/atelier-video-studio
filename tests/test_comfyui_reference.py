from app.providers.comfyui import LOCAL_MODELS
from app.providers.comfyui_reference import reference_workflow
from app.schemas import ImageGenerateRequest

PNG = b"\x89PNG\r\n\x1a\nfake"
PNG2 = b"\x89PNG\r\n\x1a\nother"
KLEIN = LOCAL_MODELS["flux2-klein-4b"]


def _req():
    return ImageGenerateRequest(provider="comfyui", model="flux2-klein-4b", prompt="x", width=1024, height=1024)


def test_one_reference_scales_to_one_megapixel():
    graph = reference_workflow(KLEIN, _req(), seed=1, reference_pngs=[PNG])
    classes = {n["class_type"] for n in graph.values()}
    assert {"LoadImage", "VAEEncode", "ReferenceLatent", "KSampler"} <= classes
    scales = [n for n in graph.values() if n["class_type"] == "ImageScaleToTotalPixels"]
    assert [s["inputs"]["megapixels"] for s in scales] == [1.0]
    refs = {k: n for k, n in graph.items() if n["class_type"] == "ReferenceLatent"}
    assert len(refs) == 2  # one on the positive, one on the negative conditioning
    sampler = graph["7"]["inputs"]
    assert sampler["positive"][0] in refs and sampler["negative"][0] in refs
    assert refs[sampler["positive"][0]]["inputs"]["conditioning"] == ["4", 0]
    assert refs[sampler["negative"][0]]["inputs"]["conditioning"] == ["5", 0]


def test_two_references_chain_on_positive_and_negative():
    graph = reference_workflow(KLEIN, _req(), seed=1, reference_pngs=[PNG, PNG2])
    loads = [n for n in graph.values() if n["class_type"] == "LoadImage"]
    scales = [n for n in graph.values() if n["class_type"] == "ImageScaleToTotalPixels"]
    refs = [k for k, n in graph.items() if n["class_type"] == "ReferenceLatent"]
    assert len(loads) == 2 and {s["inputs"]["megapixels"] for s in scales} == {0.5}
    assert loads[0]["inputs"]["image"] != loads[1]["inputs"]["image"]
    assert len(refs) == 4
    sampler = next(n for n in graph.values() if n["class_type"] == "KSampler")
    assert sampler["inputs"]["positive"][0] in refs and sampler["inputs"]["negative"][0] in refs
    assert sampler["inputs"]["positive"][0] != sampler["inputs"]["negative"][0]
    # Each chain starts at the text conditioning and every link feeds the next one.
    for tip, base in ((sampler["inputs"]["positive"][0], ["4", 0]), (sampler["inputs"]["negative"][0], ["5", 0])):
        first = graph[graph[tip]["inputs"]["conditioning"][0]]
        assert first["class_type"] == "ReferenceLatent" and first["inputs"]["conditioning"] == base
    # Every link points at an existing node.
    for node in graph.values():
        for value in node["inputs"].values():
            if isinstance(value, list):
                assert value[0] in graph
