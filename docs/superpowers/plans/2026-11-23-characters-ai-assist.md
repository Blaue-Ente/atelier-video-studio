# Характери с постоянство и AI помощ — план за изпълнение

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Добавяне на каталог с герои с AI генериране, референтни снимки за FLUX.2 klein, бележки за ограниченията на локалните модели и превключваема AI помощ във всички полета за инструкции.

**Architecture:** Възможностите на моделите се декларират в един модул (`app/image_capabilities.py`). Помощният слой (`app/assist/`) е отделен от доставчиците и се извиква през един интерфейс, който поддържа Ollama и OpenRouter. Героите се генерират през същия `ConsistencyStore` и същите ComfyUI/OpenRouter доставчици.

**Tech Stack:** Python 3.11 (venv), FastAPI, httpx, PyYAML, pytest + pytest-asyncio, ComfyUI API (0.46.0), vanilla JS UI (`app/static/app.js`, `index.html`).

**Spec:** `docs/superpowers/specs/2026-11-23-characters-ai-assist-design.md`

## Global Constraints

- Локално по подразбиране: `assist_model` = `ollama:qwen2.5:7b`; облачен модел само при избор от потребителя.
- Нищо не се харчи и не се генерира без изрично потвърждение (`confirm: true`).
- AI помощта е изключена по подразбиране (`ai_assist_enabled = false`).
- API ключове никога не се изпращат към локалния помощник.
- Настройките на Atelier остават съвместими: стари `settings.json` без новите ключове зареждат с безопасни стойности.
- Тестовете не стартират реален ComfyUI или Ollama (фалшиви транспорти).

## Review Focus

1. **Герой без референтни снимки + модел с референции:** няма грешка, има бележка „няма референтни снимки“. Тест в Task 2.
2. **Ollama не работи или връща невалиден JSON:** потребителят вижда ясна грешка, без срив на сървъра. Тест в Task 3.
3. **ComfyUI е изключен при генериране на герой:** ясна грешка, профилът се запазва като чернова. Тест в Task 4.
4. **Герой се изтрива, докато проект го ползва:** проектът не се чупи, героят се маркира като липсващ. Тест в Task 4.
5. **Стари настройки без новите ключове:** `AppSettings.from_dict` връща `ai_assist_enabled=False` и `assist_model` по подразбиране. Тест в Task 3.

---

### Task 1: Спайк — FLUX.2 klein с референтна снимка

**Files:**
- Create: `app/providers/comfyui_reference.py`
- Create: `data/spikes/flux2_reference.py` (еднократен скрипт, не е част от приложението)
- Test: `tests/test_comfyui_reference.py`

**Interfaces:**
- Consumes: `workflow_for` и `LOCAL_MODELS` от `app/providers/comfyui.py`.
- Produces: `reference_workflow(spec: LocalImageSpec, request: ImageGenerateRequest, seed: int, reference_png: bytes) -> dict` — граф, който подава референтното изображение през `LoadImage` → `ImageScaleToTotalPixels` → `VAEEncode` → `ReferenceLatent` (върху positive conditioning). Съществуващият `workflow_for` не се променя.

- [ ] **Step 1: Напиши тест за структурата на графа**

```python
# tests/test_comfyui_reference.py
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
```

- [ ] **Step 2: Пусни теста и потвърди, че пада**

Run: `.venv/Scripts/python.exe -m pytest tests/test_comfyui_reference.py -q`
Expected: FAIL (`ModuleNotFoundError: app.providers.comfyui_reference`)

- [ ] **Step 3: Реализирай `reference_workflow` в `app/providers/comfyui_reference.py`**

Граф: копирай `workflow_for` за FLUX.2 (възли 1–9), добави `LoadImage` (качва референцията в ComfyUI `input/`), `ImageScaleToTotalPixels`, `VAEEncode` (vae от `VAELoader`), и `ReferenceLatent` с `conditioning=["4", 0]`; `KSampler.positive` сочи към `ReferenceLatent`. Референцията се записва във `ComfyUI/input/` през `POST /upload/image` (multipart) — това е единствената нова HTTP стъпка.

- [ ] **Step 4: Пусни теста и потвърди, че минава**

Run: `.venv/Scripts/python.exe -m pytest tests/test_comfyui_reference.py -q`
Expected: PASS

- [ ] **Step 5: Спайк на живо (спира се, ако не е оценен)**

Скриптът `data/spikes/flux2_reference.py` генерира 2 картинки: с референтен портрет от `data/assets/` и без референция, със същия seed и промпт. Запазва двете в `data/spikes/out/` и печата времето.
Run: `.venv/Scripts/python.exe data/spikes/flux2_reference.py <asset_png>`
Expected: два PNG файла и време за двете. Потребителят оценява съвпадението визуално. Ако съвпадението е добро, в `app/image_capabilities.py` (Task 2) `flux2-klein-4b` става `reference_images = True`; иначе `"limited"`.

---

### Task 2: Възможности на моделите и бележка за ограниченията

**Files:**
- Create: `app/image_capabilities.py`
- Modify: `app/providers/comfyui.py` (добавя поле `reference_images` към `LocalImageSpec`)
- Modify: `app/providers/openrouter_images.py` (чете `input_images` от каталога)
- Modify: `app/image_service.py` (връща `reference_note` в `prepare`)
- Modify: `app/static/app.js` (показва бележката при избор на герой)
- Test: `tests/test_image_capabilities.py`

**Interfaces:**
- Consumes: `ImageModel` (`input_images: bool | None`), `ConsistencyEntity.image_paths` (`app/consistency.py`).
- Produces: `reference_support(model: ImageModel) -> Literal["yes", "limited", "no"]` и `reference_note(model: ImageModel, character_has_refs: bool) -> str | None`.

- [ ] **Step 1: Напиши тестове**

```python
# tests/test_image_capabilities.py
from app.image_capabilities import reference_note, reference_support
from app.schemas import ImageModel

def _m(**kw):
    base = dict(id="m", name="M", provider="comfyui")
    base.update(kw)
    return ImageModel(**base)

def test_support_levels():
    assert reference_support(_m(input_images=True)) == "yes"
    assert reference_support(_m(input_images=False)) == "no"
    assert reference_support(_m(input_images=None)) == "limited"

def test_note_for_local_model_without_references():
    note = reference_note(_m(id="realvisxl-lightning", input_images=False), character_has_refs=True)
    assert "не използва референтните снимки" in note
    assert "облачен модел" in note

def test_no_note_when_character_has_no_photos_and_model_is_plain():
    assert reference_note(_m(input_images=False), character_has_refs=False) is None

def test_note_when_character_has_no_photos_but_model_supports_references():
    note = reference_note(_m(input_images=True), character_has_refs=False)
    assert "няма референтни снимки" in note
```

- [ ] **Step 2: Пусни тестовете, потвърди провал**

Run: `.venv/Scripts/python.exe -m pytest tests/test_image_capabilities.py -q`
Expected: FAIL (module not found)

- [ ] **Step 3: Реализирай `app/image_capabilities.py`**

`reference_support`: `input_images` → `"yes"`/`"no"`, `None` → `"limited"`. `reference_note` връща текста на бележката по спецификацията (за `"no"` и `"limited"` при герой с снимки; за `"yes"` без снимки връща „няма референтни снимки“; иначе `None`). Списъкът с облачни модели се взима от `ImageRegistry` (`input_images` = `True`), не се хардкодва.

- [ ] **Step 4: Пусни тестовете, потвърди, че минават**

Run: `.venv/Scripts/python.exe -m pytest tests/test_image_capabilities.py -q`
Expected: PASS

- [ ] **Step 5: Интегрирай в `ImageService.prepare` и UI**

`prepare` добавя към резултата `reference_note` (ако има избран герой). В `app.js` при смяна на герой или модел бележката се показва под полето за картинки. Проверка: `curl -s -X POST http://127.0.0.1:8765/api/images/estimate -H "Content-Type: application/json" -d '{"provider":"comfyui","model":"realvisxl-lightning","character_id":"<id>","prompt":"x"}'` трябва да съдържа `reference_note`.

Run: `.venv/Scripts/python.exe -m pytest tests/test_image_capabilities.py tests/test_images.py -q`
Expected: PASS

---

### Task 3: Помощен слой и превключвател за AI помощ

**Files:**
- Create: `app/assist/__init__.py`, `app/assist/client.py`, `app/assist/field_help.py`, `app/assist/field_help.yaml`
- Modify: `app/settings_store.py` (`ai_assist_enabled: bool = False`, `assist_model: str = "ollama:qwen2.5:7b"`)
- Modify: `app/server.py` (разрешава двете настройки в `PUT /api/settings`; добавя `POST /api/assist/suggest`)
- Modify: `app/static/index.html` и `app/static/app.js` (превключвател и бутон „✨ Предложи“)
- Test: `tests/test_assist.py`

**Interfaces:**
- Consumes: `JsonLLM.complete` (`app/llm.py`, Ollama поддръжката от по-рано), `SettingsStore.current`.
- Produces:
  - `FieldHelp` (dataclass: `key: str`, `label: str`, `meaning: str`, `limits: str`), `load_field_help() -> dict[str, FieldHelp]`.
  - `async def suggest(field_key: str, current_text: str, context: dict, *, model: str, llm: JsonLLM) -> str` — връща предложен текст или вдига `ValidationFailed`.
  - `POST /api/assist/suggest` с тяло `{field, text, context}` → `{suggestion}`.

- [ ] **Step 1: Напиши тестове**

```python
# tests/test_assist.py
import pytest
from app.assist.client import suggest
from app.assist.field_help import load_field_help
from app.errors import ValidationFailed
from app.llm import JsonLLM
from app.settings_store import AppSettings
from pydantic import BaseModel

class _Suggest(BaseModel):
    text: str

class _FakeLLM(JsonLLM):
    def __init__(self, reply): 
        self.reply = reply
    async def complete(self, **kw):
        return (_Suggest.model_validate(self.reply) if self.reply else None), ("ok" if self.reply else "bad")

def test_defaults_are_off_and_local():
    s = AppSettings()
    assert s.ai_assist_enabled is False
    assert s.assist_model == "ollama:qwen2.5:7b"

def test_old_settings_keep_safe_defaults():
    s = AppSettings.from_dict({"default_provider": "openrouter"})
    assert s.ai_assist_enabled is False

def test_field_help_covers_prompt_field():
    helps = load_field_help()
    assert "prompt" in helps and helps["prompt"].meaning

@pytest.mark.asyncio
async def test_suggest_returns_text():
    out = await suggest("prompt", "a cat", {}, model="ollama:qwen2.5:7b", llm=_FakeLLM({"text": "a cat on a rooftop at dusk"}))
    assert out == "a cat on a rooftop at dusk"

@pytest.mark.asyncio
async def test_bad_json_raises_clear_error():
    with pytest.raises(ValidationFailed):
        await suggest("prompt", "a cat", {}, model="ollama:qwen2.5:7b", llm=_FakeLLM(None))
```

- [ ] **Step 2: Пусни тестовете, потвърди провал**

Run: `.venv/Scripts/python.exe -m pytest tests/test_assist.py -q`
Expected: FAIL (module not found)

- [ ] **Step 3: Реализирай**

- `field_help.yaml`: ключ на полето → `label`, `meaning`, `limits` на български (поне: `prompt`, `img_prompt`, `img_negative`, `ch_desc`, `st_desc`, `mt_script`, `provider_options`).
- `suggest`: изгражда системен промпт от `FieldHelp` и контекста, вика `llm.complete(model=..., schema=_Suggestion, retries=1)`; ако резултатът е `None`, вдига `ValidationFailed("AI помощта не върна валиден отговор. Опитай пак или смени помощния модел.")`.
- `AppSettings`: двете полета; `PUT /api/settings` ги разрешава.
- UI: превключвател в настройките и бърз превключвател до полетата; „✨ Предложи“ показва прогрес и бутон „Отказ“; резултатът се показва с „Приеми“ / „Отхвърли“, без автоматичен запис.

Run: `.venv/Scripts/python.exe -m pytest tests/test_assist.py tests/test_api.py -q`
Expected: PASS

---

### Task 4: Генериране на герой в каталога

**Files:**
- Create: `app/characters/generator.py`
- Modify: `app/server.py` (`POST /api/characters/generate` → профил; `POST /api/characters/{id}/portraits` → портрети с потвърждение)
- Modify: `app/consistency.py` (`save_character` приема `profile` в `extra`; поле `missing` при липсващ герой в проект)
- Modify: `app/static/index.html`, `app/static/app.js` (секция „Генерирай герой“)
- Test: `tests/test_character_generator.py`

**Interfaces:**
- Consumes: `suggest`-подобен LLM вход (`JsonLLM`), `ImageService.generate` (за портретите), `ConsistencyStore.save_character` / `add_image`.
- Produces:
  - `async def generate_profile(prompt: str, *, model: str, llm: JsonLLM) -> CharacterProfile` (dataclass: `name`, `age`, `look`, `outfit`, `temperament`, `distinct_marks`, `description`).
  - `async def generate_portraits(char_id: str, *, count: int, confirm: bool, images: ImageService) -> dict` — при `confirm=False` връща оценка и не генерира.

- [ ] **Step 1: Напиши тестове**

```python
# tests/test_character_generator.py
import pytest
from app.characters.generator import CharacterProfile, generate_portraits, generate_profile
from app.errors import ValidationFailed

def test_profile_requires_name_and_description():
    with pytest.raises(Exception):
        CharacterProfile.model_validate({"name": "", "description": ""})

@pytest.mark.asyncio
async def test_portraits_do_not_generate_without_confirm(fake_image_service):
    out = await generate_portraits("hero-1", count=3, confirm=False, images=fake_image_service)
    assert out["confirm_required"] is True
    assert fake_image_service.calls == 0

@pytest.mark.asyncio
async def test_portraits_fail_clearly_when_comfyui_is_down(fake_image_service_down):
    with pytest.raises(Exception) as exc:
        await generate_portraits("hero-1", count=2, confirm=True, images=fake_image_service_down)
    assert "ComfyUI" in str(exc.value)
```

(`fake_image_service` и `fake_image_service_down` са фикстури в `tests/conftest.py`, които подменят `ImageService.generate` — създай ги там.)

- [ ] **Step 2: Пусни тестовете, потвърди провал**

Run: `.venv/Scripts/python.exe -m pytest tests/test_character_generator.py -q`
Expected: FAIL (module not found)

- [ ] **Step 3: Реализирай**

- `generate_profile`: системен промпт за JSON профил, `schema=CharacterProfile`, при `None` вдига `ValidationFailed` с помощно съобщение.
- `generate_portraits`: при `confirm=False` връща `{"confirm_required": True, "count": count}`; при `confirm=True` вика `images.generate` за всеки ъгъл, добавя резултатите през `ConsistencyStore.add_image`.
- Липсващ герой в проект: `ProjectService`/`Montage` при зареждане проверява `character_id` и маркира `missing: true` вместо да гърми.

Run: `.venv/Scripts/python.exe -m pytest tests/test_character_generator.py tests/test_images.py tests/test_montage.py -q`
Expected: PASS

---

### Task 5: Цялостни тестове и проверка в браузъра

**Files:**
- Modify: `tests/test_api.py` (HTTP тестове за новите маршрути)
- No new product files

- [ ] **Step 1: Напиши HTTP тестове** за `POST /api/assist/suggest`, `POST /api/characters/generate`, `POST /api/characters/{id}/portraits` (с `confirm=false` и `true`) и `PUT /api/settings` с `ai_assist_enabled`.

- [ ] **Step 2: Пусни целия тестов пакет**

Run: `.venv/Scripts/python.exe -m pytest -q`
Expected: всички минават, с изключение на известния `test_novita_template_submit_poll`.

- [ ] **Step 3: Проверка в браузъра**

Стартирай с `launch-atelier.ps1`, отвори Characters, включи „AI помощ“, генерирай герой, виж профила, потвърди портретите, запази героя и провери бележката за ограниченията в Images с локален модел.
Expected: всички стъпки работят; при изключен ComfyUI или Ollama се вижда ясна грешка.

## Execution Handoff

Планът е записан в `docs/superpowers/plans/2026-11-23-characters-ai-assist.md`. Преди строене, моля, прегледай го и избери начин на изпълнение:

- **Subagent-driven** — отделен агент изпълнява всяка задача, после отделен рецензент я проверява. По-внимателно, но по-скъпо.
- **Native** — изпълнявам всичко в тази сесия и накрая една независима проверка на цялата работа. По-бързо и по-евтино.

Препоръчвам **Native**, защото задачите са последователни и зависят от интерфейсите на предходните, а тестовият пакет и браузърната проверка дават достатъчно сигурност.
