from app.providers.comfyui import LOCAL_MODELS
from app.providers.comfyui_reference import reference_workflow
from app.schemas import ImageGenerateRequest

PNG = b"\x89PNG\r\n\x1a\nfake"


def test_reference_graph_wires_reference_latent_into_positive():
    req = ImageGenerateRequest(provider="comfyui", model="flux2-klein-4b", prompt="x", width=1024, height=1024)
    graph = reference_workflow(LOCAL_MODELS["flux2-klein-4b"], req, seed=1, reference_png=PNG)
    classes = {n["class_type"] for n in graph.values()}
    assert {"LoadImage", "VAEEncode", "ReferenceLatent", "KSampler"} <= classes
    ref = next(n for n in graph.values() if n["class_type"] == "ReferenceLatent")
    assert ref["inputs"]["conditioning"] == ["4", 0]
    assert graph["7"]["inputs"]["positive"] == [next(k for k, n in graph.items() if n is ref), 0]
