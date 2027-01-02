import base64
import json
import mimetypes
import re
import time
import logging

import requests
from django.conf import settings
from pathlib import Path

ALLOWED_MIME_TYPES = {
    "image/jpeg", "image/png", "image/webp", "application/pdf",
}


def extract_purchase_bill_data(uploaded_file):
    """Extract supplier, invoice, tax summary and item rows using Google Gemini."""
    api_key = (getattr(settings, 'GEMINI_KEY', '') or getattr(settings, 'GEMINI_API_KEY', '')).strip()

    if not api_key:
        raise ValueError("KEY is not configured.")

    file_name = getattr(uploaded_file, "name", "purchase-bill")
    mime_type = (
        getattr(uploaded_file, "content_type", None)
        or mimetypes.guess_type(file_name)[0]
        or "application/octet-stream"
    ).lower()
    if mime_type not in ALLOWED_MIME_TYPES:
        raise ValueError("Upload a JPG, PNG, WEBP image or PDF file.")

    if hasattr(uploaded_file, "read"):
        image_data = uploaded_file.read()
        if hasattr(uploaded_file, "seek"):
            uploaded_file.seek(0)
    else:
        image_data = uploaded_file
    if not image_data:
        raise ValueError("The uploaded bill is empty.")

    prompt = """
You are an expert Indian pharmacy wholesale purchase-invoice extraction system.
Read the entire supplied invoice image/PDF carefully. Return only valid JSON.
Never invent, estimate, infer or fill missing values. Use null when unreadable or absent.
Keep every product row aligned horizontally: product, packing, HSN, MRP, batch,
expiry, quantity, free quantity, PTR, PTS, purchase rate, discount, GST rate,
GST amount, net rate and line amount must belong to the same printed row.
IMPORTANT RATE EXTRACTION:
- Read the actual numeric value printed in columns labelled "Pur Rate",
  "Purchase Rate", "Purchase Price" or "Rate" into purchase_rate.
- If the invoice has a PTR column, copy that exact value into ptr.
- If the invoice has a PTS column, copy that exact value into pts AND use
  that same PTS value as purchase_rate for this wholesale purchase entry.
- PTS has priority over PTR when setting purchase_rate. Never map PTR into
  purchase_rate when a PTS value is present.
- If there is no PTS column, use an explicitly labelled Pur Rate / Purchase
  Rate / Purchase Price column as purchase_rate. If neither exists, use a
  generic Rate column only when its meaning is clearly the buyer's purchase
  rate. Keep PTR separately in ptr.
- If a separate Net Rate is printed, copy it into net_rate separately.
- Never use MRP as purchase_rate and never calculate purchase_rate from MRP.
- Extract all printed numeric values independently and preserve decimals exactly.
Extract:
supplier_name, supplier_address, supplier_gstin, supplier_phone,
party_name (buyer/customer), party_address, party_gstin,
invoice_number, invoice_date (YYYY-MM-DD), due_date (YYYY-MM-DD),
payment_mode (Cash/Credit/null), transport, sales_man,
gross_amount, discount_total, taxable_amount, cgst_amount, sgst_amount,
igst_amount, tax_amount, net_amount, currency.
items is an array. Each item has:
product_name, company_name, packing, hsn_code, mrp, batch_number,
expiry_date (MM/YYYY where possible), quantity, free_quantity, ptr,
pts, purchase_rate, discount_percent, gst_rate, gst_amount, net_rate,
amount.
Use numeric JSON values for amounts/quantities, and null if not visible.
Do not mistake the buyer/party for the supplier. Payment mode must be read
from the invoice; if absent return null. Do not create sample rows.
Schema:
{"supplier_name":null,"supplier_address":null,"supplier_gstin":null,
"party_name":null,"party_address":null,"party_gstin":null,
"invoice_number":null,"invoice_date":null,"due_date":null,
"payment_mode":null,"transport":null,"sales_man":null,
"gross_amount":null,"discount_total":null,"taxable_amount":null,
"cgst_amount":null,"sgst_amount":null,"igst_amount":null,
"tax_amount":null,"net_amount":null,
"items":[{"product_name":null,"company_name":null,"packing":null,
"hsn_code":null,"mrp":null,"batch_number":null,"expiry_date":null,
"quantity":null,"free_quantity":null,"ptr":null,"pts":null,
"purchase_rate":null,"discount_percent":null,"gst_rate":null,
"gst_amount":null,"net_rate":null,"amount":null}]}
"""
    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {"inlineData": {
                    "mimeType": mime_type,
                    "data": base64.b64encode(image_data).decode("utf-8"),
                }},
            ],
        }],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "maxOutputTokens": 4096},
    }

    last_error = "Gemini did not return a response."
    # Try the fast extraction model first, then a stronger Flash fallback
    # when Google reports temporary capacity pressure or the model is unavailable.
    model_names = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    started_at = time.perf_counter()

    with requests.Session() as session:
        for model_index, model_name in enumerate(model_names):
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:generateContent"
            )
            # Retry transient capacity/network errors with bounded exponential
            # backoff. If this model remains overloaded, continue to fallback.
            for attempt in range(3):
                try:
                    response = session.post(
                        url,
                        headers={
                            "Content-Type": "application/json",
                            "x-goog-api-key": api_key,
                        },
                        json=payload,
                        timeout=(10, 60),
                    )

                    if response.status_code == 200:
                        parts = response.json()["candidates"][0]["content"]["parts"]
                        raw_text = next((p.get("text", "") for p in parts if p.get("text")), "")
                        cleaned = raw_text.strip()
                        if not cleaned:
                            finish_reason = response.json().get('candidates', [{}])[0].get('finishReason', 'unknown')
                            raise ValueError(f'Gemini returned empty text (finish reason: {finish_reason}). Try a clearer or smaller invoice image.')
                        fenced = re.search(r'```(?:json)?\s*(.*?)\s*```', cleaned, re.S)
                        if fenced:
                            cleaned = fenced.group(1).strip()
                        try:
                            data = json.loads(cleaned)
                        except json.JSONDecodeError as exc:
                            raise ValueError('returned invalid invoice JSON. Please retry with a clearer invoice image.') from exc
                        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                            raise ValueError("returned an invalid invoice structure.")
                        elapsed = time.perf_counter() - started_at
                        return data

                    try:
                        error_data = response.json()
                        error_message = error_data.get("error", {}).get(
                            "message", response.text[:400]
                        )
                    except ValueError:
                        error_message = response.text[:400]
                    last_error = f"{model_name} returned HTTP {response.status_code}: {error_message}"

                    # A model-not-found response can fall through to the
                    # larger Flash model. Capacity/rate-limit errors should
                    # not trigger a second model request.
                    if response.status_code == 404:
                        break
                    if response.status_code in (408, 429, 500, 502, 503, 504):
                        if attempt < 2:
                            time.sleep(1.5 * (2 ** attempt))
                            continue
                        # Capacity errors on the primary model should try fallback.
                        if model_index < len(model_names) - 1:
                            break
                    raise RuntimeError(last_error)

                except (requests.RequestException, KeyError, IndexError, json.JSONDecodeError) as exc:
                    last_error = str(exc)
                    if attempt == 0:
                        time.sleep(1)
                        continue
                    raise RuntimeError(f"Could not read this bill with Gemini: {last_error}") from exc

    raise RuntimeError(f"Could not read this bill : {last_error}")
