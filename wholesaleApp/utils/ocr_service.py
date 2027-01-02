import base64
import json
import mimetypes
import os
from pathlib import Path
import re
import time
import random

import requests
from dotenv import load_dotenv
from django.conf import settings


load_dotenv()

ALLOWED_MIME_TYPES = {
    "image/jpeg", "image/png", "image/webp", "application/pdf",
}
# Project root: D:\easy-pharma-wholesale
BASE_DIR = Path(__file__).resolve().parent.parent


def extract_purchase_bill_data(uploaded_file):
    """Extract supplier, invoice, tax summary and item rows using Google Gemini."""
    api_key =api_key = settings.GEMINI_KEY

    if not api_key:
        raise ValueError("GEMINI_KEY is not configured.")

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
expiry, quantity, free quantity, PTR, PTS, discount, GST rate, GST amount,
net rate and line amount must belong to the same printed row.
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
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
    }

    last_error = "not responding."
    

    RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}
    for model_name in ("gemini-3.8-flash", "gemini-3.5-flash-lite"):
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent?key={api_key}"
        )
        for attempt in range(2):
            try:
                response = requests.post(
                    url, headers={"Content-Type": "application/json"},
                    json=payload, timeout=60,
                )
                if response.status_code == 200:
                    parts = response.json()["candidates"][0]["content"]["parts"]
                    raw_text = next((p.get("text", "") for p in parts if p.get("text")), "")
                    cleaned = raw_text.strip()
                    fenced = re.search(r"\`\`\`(?:json)?\s*(.*?)\s*\`\`\`", cleaned, re.S)
                    if fenced:
                        cleaned = fenced.group(1)
                    data = json.loads(cleaned)
                    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                        raise ValueError("Gemini returned an invalid invoice structure.")
                    return data
                
                if response.status_code in RETRYABLE_STATUS_CODES:
                    if attempt < 3:
                        delay = min(2 ** attempt, 8) + random.uniform(0, 0.5)
                        time.sleep(delay)
                        continue

                error_data = response.json()
                last_error = error_data.get("error", {}).get(
                    "message", response.text[:500]
                )
                break

            except requests.RequestException as exc:
                last_error = str(exc)
                if attempt < 3:
                    time.sleep(min(2 ** attempt, 8))
                else:
                    break
    raise RuntimeError(f"Could not read this bill with Gemini: {last_error}")
