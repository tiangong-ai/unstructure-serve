from typing import Callable, Optional

from PIL import Image
from google import genai

from src.config.config import GENIMI_API_KEY
from src.services.vision_prompts import build_vision_prompt

client = genai.Client(api_key=GENIMI_API_KEY) if GENIMI_API_KEY else None

DEFAULT_VISION_MODEL = "gemini-2.5-flash"


def _get_client():
    global client
    if client is None:
        client = genai.Client(api_key=GENIMI_API_KEY)
    return client


def _resolve_model(explicit: Optional[str] = None) -> str:
    if explicit:
        return explicit
    return DEFAULT_VISION_MODEL


def vision_completion_genimi(
    image_path: str,
    context: str = "",
    model: Optional[str] = None,
    prompt: Optional[str] = None,
    output_validator: Optional[Callable[[str], None]] = None,
) -> str:
    image = Image.open(image_path)
    prompt_text = build_vision_prompt(context, prompt)

    response = _get_client().models.generate_content(
        model=_resolve_model(model),
        contents=[image, prompt_text],
    )

    text = response.text
    if output_validator is not None:
        output_validator(text)
    return text
