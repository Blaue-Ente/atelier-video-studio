# Changelog

## 1.4.0

- fal.ai is a first-class video provider next to OpenRouter. Atelier submits to `https://queue.fal.run/<model>` with `Authorization: Key $FAL_KEY`, polls status, fetches the result, and stores the MP4 in the gallery.
- Key from `FAL_KEY` or alias `FAL_API_KEY`. Never logged or printed. CDN downloads omit the key.
- Models: default MiniMax H3 Max Turbo image-to-video and text-to-video; H3 Max i2v/t2v; Wan 2.2 5B Fast t2v; Wan 2.2 A14B Turbo t2v; LTX-Video 13B 0.9.8 distilled i2v.
- Price table for estimate→confirm (including Montage hero beats): H3 Max Turbo **$0.015/s**, H3 Max **$0.03/s**; Wan and LTX use listed fal rates and can be overlaid in `data/manual_models.json`.
- `python -m app bench-i2v` runs N identical i2v jobs per model from one gallery still and writes cost, latency, and output paths to CSV.
