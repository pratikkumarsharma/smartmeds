"""
gemini_service.py — Google Gemini AI integration
──────────────────────────────────────────────────
Uses the google-genai SDK for medicine enrichment, cheap alternative
suggestions, and prescription OCR. Includes model fallback, caching,
and robust JSON repair for truncated responses.
"""

import os
import re
import json
import logging
from dotenv import load_dotenv

load_dotenv()

from google import genai
from google.genai import types

try:
    from groq import Groq
except ImportError:
    Groq = None

logger = logging.getLogger(__name__)

# ── Client setup ─────────────────────────────────────────────────────────────
_API_KEY = os.getenv("GEMINI_API_KEY", "")
_GEMINI_AVAILABLE = False
client = None

if _API_KEY:
    client = genai.Client(api_key=_API_KEY)
    _GEMINI_AVAILABLE = True
else:
    logger.warning("GEMINI_API_KEY not set — Gemini features disabled.")

# ── Groq setup ───────────────────────────────────────────────────────────────
_GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
_GROQ_AVAILABLE = False
groq_client = None

if _GROQ_API_KEY and Groq is not None:
    try:
        groq_client = Groq(api_key=_GROQ_API_KEY)
        _GROQ_AVAILABLE = True
    except Exception as exc:
        logger.warning(f"Groq setup failed: {exc}")
else:
    logger.warning("GROQ_API_KEY not set or groq library not installed")

# Models in priority order — if one is quota-exhausted, try the next
_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
    "gemini-1.5-flash",
    "gemini-1.5-pro",
    "gemini-pro"
]

# Simple in-memory cache to avoid repeated API calls for the same medicine
_cache: dict[str, dict] = {}


# ── Helpers ──────────────────────────────────────────────────────────────────

def clean_json_response(text):
    """
    Strip markdown fences and parse JSON safely.
    Handles truncated responses by attempting repair.
    """
    if not text:
        return None

    # Step 1: Strip markdown code fences
    json_match = re.search(r'```(?:json)?\s*(.*?)\s*```', text, re.DOTALL)
    if json_match:
        text = json_match.group(1)

    # Step 2: Extract array or object
    # Try to find complete JSON first
    for pattern in [r'(\[.*\])', r'(\{.*\})']:
        match = re.search(pattern, text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except json.JSONDecodeError:
                # Try to repair truncated JSON
                repaired = _repair_truncated_json(match.group(1))
                if repaired is not None:
                    return repaired

    # Step 3: Try raw text
    try:
        return json.loads(text.strip())
    except json.JSONDecodeError:
        pass

    # Step 4: Try to repair raw text as JSON
    repaired = _repair_truncated_json(text.strip())
    if repaired is not None:
        return repaired

    logger.error("Gemini JSON parse failed for text: %s...", text[:200])
    return None


def _repair_truncated_json(text: str):
    """
    Attempt to repair truncated JSON by closing open brackets/braces/strings.
    Handles responses cut off mid-string or mid-object.
    """
    if not text:
        return None

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Track open structures
    repaired = text.rstrip()
    in_string = False
    escape_next = False
    stack = []

    for ch in repaired:
        if escape_next:
            escape_next = False
            continue
        if ch == '\\':
            escape_next = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch in ('{', '['):
            stack.append(ch)
        elif ch == '}' and stack and stack[-1] == '{':
            stack.pop()
        elif ch == ']' and stack and stack[-1] == '[':
            stack.pop()

    # If we're in a string, close it
    if in_string:
        repaired += '"'

    # Close any open structures
    for opener in reversed(stack):
        if opener == '{':
            # Remove trailing comma if present
            repaired = repaired.rstrip().rstrip(',')
            repaired += '}'
        elif opener == '[':
            repaired = repaired.rstrip().rstrip(',')
            repaired += ']'

    try:
        return json.loads(repaired)
    except json.JSONDecodeError:
        # Last resort: try to extract just the first complete object from an array
        try:
            # Find first complete object in a truncated array
            first_obj = re.search(r'\{[^{}]*\}', repaired)
            if first_obj:
                single = json.loads(first_obj.group())
                return [single]  # At least return one result
        except json.JSONDecodeError:
            pass

    return None


def _call(prompt, max_tokens=1500):
    """Call Gemini or Groq with automatic model fallback on quota exhaustion."""
    
    # Try Groq first if available (faster, higher limits)
    if _GROQ_AVAILABLE and groq_client:
        try:
            chat_completion = groq_client.chat.completions.create(
                messages=[{"role": "user", "content": prompt}],
                model="llama-3.3-70b-versatile",
                temperature=0.2,
                max_tokens=max_tokens,
            )
            resp = chat_completion.choices[0].message.content
            if resp:
                logger.info("Groq call succeeded with model: llama-3.3-70b-versatile")
                return resp
        except Exception as exc:
            logger.warning("Groq API error or quota exhausted, falling back to Gemini: %s", exc)

    if not _GEMINI_AVAILABLE or not client:
        return None

    for model_id in _MODELS:
        try:
            # Enable Google Search to allow searching 1mg
            config_dict = {
                "max_output_tokens": max_tokens,
                "temperature": 0.2,
                "tools": [{"googleSearch": {}}]
            }
            try:
                config = types.GenerateContentConfig(**config_dict)
            except Exception:
                # Fallback if SDK doesn't support it
                config = types.GenerateContentConfig(
                    max_output_tokens=max_tokens,
                    temperature=0.2,
                )
                
            resp = client.models.generate_content(
                model=model_id,
                contents=prompt,
                config=config,
            )
            if resp.text:
                logger.info("Gemini call succeeded with model: %s", model_id)
                return resp.text
        except Exception as exc:
            err_str = str(exc)
            if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                logger.warning("Model %s quota exhausted, trying next...", model_id)
                continue  # Try next model
            else:
                logger.error("Gemini API error on %s: %s", model_id, err_str[:200])
                return None  # Non-quota error, don't retry

    logger.error("All Gemini models exhausted or failed")
    return None


def _call_vision(prompt, image_data, mime_type="image/jpeg", max_tokens=600):
    """Vision call with model fallback (for prescription scanning)."""
    if not _GEMINI_AVAILABLE or not client:
        return None

    image_part = types.Part.from_bytes(data=image_data, mime_type=mime_type)

    for model_id in _MODELS:
        try:
            resp = client.models.generate_content(
                model=model_id,
                contents=[prompt, image_part],
                config=types.GenerateContentConfig(
                    max_output_tokens=max_tokens,
                    temperature=0.1,
                ),
            )
            if resp.text:
                logger.info("Gemini vision call succeeded with model: %s", model_id)
                return resp.text
        except Exception as exc:
            err_str = str(exc)
            if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                logger.warning("Vision model %s quota exhausted, trying next...", model_id)
                continue
            else:
                logger.error("Gemini Vision error on %s: %s", model_id, err_str[:200])
                return None

    logger.error("All Gemini vision models exhausted or failed")
    return None


# ── Public API ───────────────────────────────────────────────────────────────

def enrich_medicine(brand_name, salt_composition=""):
    """
    Returns highly detailed enriched medicine info.
    Includes Safety Warnings, Food Interactions, and Storage.
    Uses cache to avoid redundant API calls.
    """
    cache_key = f"enrich:{brand_name.lower()}:{salt_composition.lower()}"
    if cache_key in _cache:
        return _cache[cache_key]

    prompt = f"""
You are a pharmacology expert. For the medicine below, return ONLY a JSON object 
(no markdown, no explanation) with these exact keys:

{{
  "uses": "detailed list of conditions treated",
  "side_effects": "common and serious side effects",
  "dosage_guidance": "one sentence on typical administration frequency",
  "category": "Antibiotic | Pain Relief | Gastro | Cardiac | Diabetes | Allergy | Respiratory | Supplements | Antiviral | Antifungal | Neurological | Other",
  "description": "Professional 2-sentence summary of pharmacological action",
  "safety_warnings": "specific warnings regarding alcohol, pregnancy, or driving",
  "food_interactions": "any significant food or drink restrictions",
  "storage": "recommended storage temperature and conditions"
}}

Medicine: {brand_name}
Salt/Composition: {salt_composition or "unknown"}
"""
    raw = _call(prompt)
    if not raw:
        # Robust fallback matching the new keys
        fallback = {
            "uses": f"Treatment for conditions associated with {salt_composition or brand_name}.",
            "side_effects": "Consult a physician for side effect profile.",
            "dosage_guidance": "As directed by your healthcare provider.",
            "category": "General",
            "description": f"{brand_name} is a medication used to manage symptoms related to its active ingredients.",
            "safety_warnings": "Avoid alcohol; consult doctor if pregnant.",
            "food_interactions": "No general interactions known; check with pharmacist.",
            "storage": "Store in a cool, dry place away from sunlight."
        }
        return fallback

    result = clean_json_response(raw)
    if isinstance(result, dict):
        _cache[cache_key] = result
        return result
    return {}


def find_cheap_alternatives(brand_name, salt_composition, current_price=50):
    """
    Suggests cheaper generic alternatives with same salt composition.
    Returns a list of alternatives with estimated prices.
    Uses cache to avoid redundant API calls.
    """
    cache_key = f"alts:{brand_name.lower()}:{salt_composition.lower()}"
    if cache_key in _cache:
        cached = _cache[cache_key]
        return cached if isinstance(cached, list) else []

    prompt = f"""
You are an Indian pharmaceutical expert. Please search tata1mg.com (Tata 1mg) for accurate real-time data.
Original medicine: {brand_name}
Salt composition: {salt_composition}
Current MRP: ₹{current_price}

List 6-8 REAL cheaper alternative medicines available on Tata 1mg with the SAME
salt composition. Include a mix of popular generics and branded generics.
Focus on brands from: Cipla, Sun Pharma, Dr. Reddy's, Mankind, Alkem, Zydus, USV,
Torrent, Jan Aushadhi (PMBJP), Micro Labs, Lupin, Ipca.

IMPORTANT: Return ONLY a valid JSON array. Keep each description SHORT.
[
  {{
    "brand_name": "alternative medicine name",
    "manufacturer": "company name",
    "salt_composition": "{salt_composition}",
    "estimated_price": price_as_number_in_INR,
    "savings_percent": percentage_saved_compared_to_{current_price},
    "why_cheaper": "1 line reason",
    "is_generic": true,
    "available_india": true
  }}
]
"""
    raw = _call(prompt, max_tokens=2000)
    if not raw:
        return []
    result = clean_json_response(raw)
    if isinstance(result, list):
        # Filter out invalid entries
        valid = [item for item in result
                 if isinstance(item, dict) and item.get("brand_name")]
        _cache[cache_key] = valid
        return valid
    return []


def parse_prescription_image(image_data, mime_type="image/jpeg"):
    """
    Uses Gemini Vision to extract medicine names from a prescription image.
    """
    if not _GEMINI_AVAILABLE or not client:
        return {"medicines": []}

    prompt = """
Extract ALL medicine names from this image.
Return ONLY a JSON object: {"medicines": ["name1", "name2"]}
"""
    raw = _call_vision(prompt, image_data, mime_type)
    if not raw:
        return {"medicines": []}

    result = clean_json_response(raw)
    return result if isinstance(result, dict) else {"medicines": []}