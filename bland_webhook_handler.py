#!/usr/bin/env python3
"""
Nation Guard Insurance - Bland.ai Post-Call Webhook Handler
Receives call completion data from Bland.ai and updates Airtable CRM.
Also sends automated Twilio SMS when leads agree to receive application link.

Deploy on Render. Set environment variables:
  AIRTABLE_TOKEN
  TWILIO_ACCOUNT_SID
  TWILIO_AUTH_TOKEN
  TWILIO_FROM_NUMBER

Webhook URL: https://nation-guard-webhook.onrender.com/webhook/call-complete
"""

from flask import Flask, request, jsonify
from datetime import datetime, timedelta
import requests
import json
import os
import logging
import re

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ============================================================
# CONFIGURATION
# ============================================================

AIRTABLE_TOKEN = os.environ.get("AIRTABLE_TOKEN", "")
AIRTABLE_BASE_ID = "appz0jpxZH1JAIvYA"
AIRTABLE_TABLE_ID = "tblBFosYnWkBjx6Yg"

TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")
TWILIO_FROM_NUMBER = os.environ.get("TWILIO_FROM_NUMBER", "+13608864781")

# Application link — update when website/form is live
APPLICATION_LINK = os.environ.get("APPLICATION_LINK", "https://forms.gle/nationguard")

# Airtable field IDs
FIELDS = {
    "outreach_status":    "fld13J0esh5wQbgxa",
    "first_outreach_date":"fldI6Y3Jp2EhVswMZ",
    "last_contact_date":  "fld87OFO8GY1qGPNI",
    "next_followup_date": "fldTQbi3xRPyQXAUT",
    "notes":              "fldNYZNvYcE0BfudZ",
    "close_loss_reason":  "fldTVSkDgLlxf8Ji2",
    "email":              "fldPArA7YB9e2xD1o",
    "lead_temperature":   "fldDm8IeoWe6JcK7O",
}

# Outreach Status values
STATUS = {
    "new":             "New - Not Contacted",
    "outreach_sent":   "Outreach Sent",
    "replied":         "Replied",
    "quote_requested": "Quote Requested",
    "quoted":          "Quoted",
    "bound":           "Bound",
    "lost":            "Lost",
    "do_not_contact":  "Do Not Contact",
}

# Lead Temperature values
TEMPERATURE = {
    "hot":          "Hot",
    "warm":         "Warm",
    "cold":         "Cold",
    "not_engaged":  "Not Engaged",
    "dnc":          "Do Not Contact",
}

AIRTABLE_HEADERS = {
    "Authorization": f"Bearer {AIRTABLE_TOKEN}",
    "Content-Type": "application/json",
}


# ============================================================
# TWILIO SMS
# ============================================================

def send_sms(to_number, owner_name, language="english"):
    """
    Send SMS with application link to the lead.
    Called after a live call where the lead agreed to receive the application.
    """
    if not TWILIO_ACCOUNT_SID or not TWILIO_AUTH_TOKEN:
        logger.warning("Twilio credentials not set — skipping SMS")
        return False

    # Clean phone number — ensure E.164 format
    clean_number = re.sub(r'\D', '', str(to_number))
    if not clean_number.startswith('1'):
        clean_number = '1' + clean_number
    to_e164 = '+' + clean_number

    # Build message based on language
    if language == "spanish":
        message = (
            f"Hola {owner_name}! Soy Sara de Nation Guard Insurance. "
            f"Aquí está el enlace de la solicitud que discutimos: {APPLICATION_LINK} "
            f"Toma 5 minutos. Preguntas? Responde a este número o escribe a sales@nationguardinsurance.com"
        )
    else:
        message = (
            f"Hey {owner_name}! It's Sarah from Nation Guard Insurance. "
            f"Here's the application link we discussed: {APPLICATION_LINK} "
            f"Takes 5 minutes. Questions? Reply to this number or email sales@nationguardinsurance.com"
        )

    try:
        resp = requests.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_ACCOUNT_SID}/Messages.json",
            auth=(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN),
            data={
                "From": TWILIO_FROM_NUMBER,
                "To": to_e164,
                "Body": message,
            }
        )

        if resp.status_code in (200, 201):
            data = resp.json()
            logger.info(f"SMS sent to {to_e164} | SID: {data.get('sid')} | Status: {data.get('status')}")
            return True
        else:
            logger.error(f"SMS failed: {resp.status_code} {resp.text[:300]}")
            return False

    except Exception as e:
        logger.error(f"SMS exception: {str(e)}")
        return False


# ============================================================
# CALL OUTCOME CLASSIFICATION
# ============================================================

def extract_variables(call_data):
    """
    Extract pathway variables from the call data.
    Bland.ai sends extracted variables in the 'variables' field.
    Also checks 'pathway_logs' and 'extracted_variables'.
    """
    variables = {}

    # v2 pathway variables come through in several possible fields
    for field in ["variables", "extracted_variables", "pathway_variables"]:
        v = call_data.get(field)
        if isinstance(v, dict):
            variables.update(v)

    return variables


def classify_call_outcome(call_data):
    """
    Analyze Bland.ai call data to determine the outcome.
    Returns: (status, notes, temperature, next_followup_days, loss_reason, captured_email, should_send_sms)
    """
    transcript = call_data.get("concatenated_transcript", "")
    transcript_lower = transcript.lower()
    call_length = call_data.get("call_length", 0)  # seconds
    status_msg = call_data.get("status", "")
    end_reason = call_data.get("end_reason", "")
    answered_by = call_data.get("answered_by", "unknown")

    # Extract pathway variables (from Pathways v2)
    variables = extract_variables(call_data)
    sms_confirmed = str(variables.get("sms_confirmed", "false")).lower() in ("true", "1", "yes")
    phone_confirmed = str(variables.get("phone_confirmed", "false")).lower() in ("true", "1", "yes")
    email_from_pathway = variables.get("email_address", "")
    callback_time = variables.get("callback_time", "")

    # Also scan transcript for email addresses as backup
    email_pattern = r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}'
    emails_found = re.findall(email_pattern, transcript)
    # Filter out our own domain
    emails_found = [e for e in emails_found if "nationguard" not in e.lower()]
    captured_email = email_from_pathway if email_from_pathway else (emails_found[0] if emails_found else None)

    # ---- CLASSIFICATION LOGIC ----

    # 1. Failed / bad number
    if status_msg in ("failed", "busy") or (call_length == 0 and answered_by == "unknown"):
        return (
            STATUS["outreach_sent"],
            f"AI call - {status_msg}. Bad number or could not connect. Duration: {call_length}s",
            TEMPERATURE["not_engaged"],
            7,
            None,
            None,
            False,
        )

    # 2. No answer / voicemail / very short
    if answered_by == "voicemail" or status_msg in ("no-answer", "voicemail") or call_length < 15:
        return (
            STATUS["outreach_sent"],
            f"AI call - voicemail/no answer. Left message. Duration: {call_length}s",
            TEMPERATURE["cold"],
            3,
            None,
            None,
            False,
        )

    # 3. SMS confirmed + optional email = HOT WIN
    if sms_confirmed or (email_from_pathway and len(email_from_pathway) > 3):
        sms_note = " SMS to be sent." if sms_confirmed else ""
        email_note = f" Email: {captured_email}." if captured_email else ""
        return (
            STATUS["quote_requested"],
            f"AI call - SUCCESS! Lead agreed to application.{sms_note}{email_note} Duration: {call_length}s",
            TEMPERATURE["hot"],
            2,
            None,
            captured_email,
            sms_confirmed,  # only send SMS if they confirmed
        )

    # 4. Email in transcript = HOT WIN (legacy fallback for task-mode calls)
    if captured_email:
        return (
            STATUS["quote_requested"],
            f"AI call - SUCCESS! Email captured: {captured_email}. Application to be sent. Duration: {call_length}s",
            TEMPERATURE["hot"],
            2,
            None,
            captured_email,
            False,  # no SMS for email capture (already have contact method)
        )

    # 5. Do Not Contact signals
    dnc_signals = ["take me off", "don't call", "do not call", "stop calling",
                   "remove my number", "remove me", "no llamar", "no me llames"]
    if any(sig in transcript_lower for sig in dnc_signals):
        return (
            STATUS["do_not_contact"],
            f"AI call - requested no further contact. Duration: {call_length}s",
            TEMPERATURE["dnc"],
            None,
            "Requested removal from call list",
            None,
            False,
        )

    # 6. Wants human callback
    human_signals = ["talk to a person", "real person", "keaton", "have someone call",
                     "talk to somebody", "call me back", "persona real"]
    if any(sig in transcript_lower for sig in human_signals):
        cb_note = f" Requested callback: {callback_time}." if callback_time else ""
        return (
            STATUS["replied"],
            f"AI call - requested human callback.{cb_note} Duration: {call_length}s. NEEDS HUMAN FOLLOW-UP.",
            TEMPERATURE["warm"],
            0,
            None,
            None,
            False,
        )

    # 7. Callback scheduled
    if callback_time and len(callback_time) > 2:
        return (
            STATUS["replied"],
            f"AI call - callback scheduled: {callback_time}. Duration: {call_length}s",
            TEMPERATURE["warm"],
            7,
            None,
            None,
            False,
        )

    # 8. Follow-up signals
    followup_signals = ["call back", "circle back", "follow up", "next month",
                        "renewal", "try again", "reach out", "llama después",
                        "meses", "mes que viene"]
    if any(sig in transcript_lower for sig in followup_signals):
        followup_days = 30
        if "next week" in transcript_lower or "la próxima semana" in transcript_lower:
            followup_days = 7
        elif "couple weeks" in transcript_lower or "two weeks" in transcript_lower:
            followup_days = 14
        elif "few months" in transcript_lower or "couple months" in transcript_lower:
            followup_days = 60
        elif "6 months" in transcript_lower or "six months" in transcript_lower:
            followup_days = 180

        return (
            STATUS["replied"],
            f"AI call - follow-up requested (~{followup_days} days). Duration: {call_length}s",
            TEMPERATURE["warm"],
            followup_days,
            None,
            None,
            False,
        )

    # 9. Engaged but didn't convert
    engaged_signals = ["state farm", "farmers", "progressive", "allstate", "currently with",
                       "paying about", "employees", "workers comp", "general liability",
                       "tengo seguro", "ya tengo", "responsabilidad", "compensación"]
    if any(sig in transcript_lower for sig in engaged_signals):
        return (
            STATUS["replied"],
            f"AI call - engaged, discussed coverage but no conversion. Duration: {call_length}s",
            TEMPERATURE["warm"],
            7,
            None,
            None,
            False,
        )

    # 10. Short live call with no clear signal
    if call_length < 60:
        return (
            STATUS["outreach_sent"],
            f"AI call - answered but short/unclear. Duration: {call_length}s",
            TEMPERATURE["warm"],
            7,
            None,
            None,
            False,
        )

    # 11. Longer call, no conversion
    return (
        STATUS["replied"],
        f"AI call - had conversation, no conversion. Duration: {call_length}s. Review transcript.",
        TEMPERATURE["warm"],
        3,
        None,
        None,
        False,
    )


# ============================================================
# AIRTABLE UPDATE
# ============================================================

def update_airtable_record(record_id, status, notes, temperature, next_followup_days, loss_reason, captured_email):
    """Update the Airtable record with call outcome data."""

    today = datetime.now().strftime("%Y-%m-%d")

    fields = {
        FIELDS["outreach_status"]:    status,
        FIELDS["last_contact_date"]:  today,
        FIELDS["notes"]:              notes,
        FIELDS["lead_temperature"]:   temperature,
    }

    if next_followup_days is not None:
        followup_date = (datetime.now() + timedelta(days=next_followup_days)).strftime("%Y-%m-%d")
        fields[FIELDS["next_followup_date"]] = followup_date

    if loss_reason:
        fields[FIELDS["close_loss_reason"]] = loss_reason

    if captured_email:
        fields[FIELDS["email"]] = captured_email

    url = f"https://api.airtable.com/v0/{AIRTABLE_BASE_ID}/{AIRTABLE_TABLE_ID}/{record_id}"

    resp = requests.patch(url, headers={
        "Authorization": f"Bearer {AIRTABLE_TOKEN}",
        "Content-Type": "application/json",
    }, json={"fields": fields})

    if resp.status_code == 200:
        logger.info(f"Airtable updated: {record_id} → {status}")
        return True
    else:
        logger.error(f"Airtable update failed: {resp.status_code} {resp.text[:300]}")
        return False


# ============================================================
# WEBHOOK ENDPOINT
# ============================================================

@app.route("/webhook/call-complete", methods=["POST"])
def handle_call_complete():
    """
    Receives POST from Bland.ai when a call completes.
    Handles both v1 (task mode) and v2 (pathway mode) call formats.
    """
    try:
        call_data = request.json
        if not call_data:
            return jsonify({"error": "No data received"}), 400

        call_id = call_data.get("call_id", "unknown")
        logger.info(f"Webhook received: call {call_id}")

        # Get Airtable record ID — try both v1 and v2 locations
        metadata = call_data.get("metadata") or {}
        request_data = call_data.get("request_data") or {}

        record_id = (
            metadata.get("record_id") or
            metadata.get("airtable_record_id") or
            request_data.get("record_id")
        )

        if not record_id:
            logger.warning(f"No record_id found for call {call_id}")
            return jsonify({"status": "skipped", "reason": "no record_id"}), 200

        # Get lead details from request_data (v2 pathway) or metadata (v1)
        owner_name = request_data.get("owner_name") or metadata.get("owner_name", "there")
        phone = call_data.get("to") or request_data.get("phone", "")
        language = request_data.get("language") or metadata.get("language", "english")

        # Classify the outcome
        status, notes, temperature, followup_days, loss_reason, email, should_sms = classify_call_outcome(call_data)

        # Append call reference
        notes = f"{notes}\nCall ID: {call_id}"

        # Update Airtable
        success = update_airtable_record(
            record_id, status, notes, temperature, followup_days, loss_reason, email
        )

        # Send SMS if lead agreed
        sms_sent = False
        if should_sms and phone:
            sms_sent = send_sms(phone, owner_name, language)
            if sms_sent:
                # Append SMS note to Airtable
                update_airtable_record(
                    record_id,
                    status,
                    notes + f"\nSMS sent to {phone} with application link.",
                    temperature,
                    followup_days,
                    loss_reason,
                    email
                )

        return jsonify({
            "status": "success" if success else "error",
            "call_id": call_id,
            "record_id": record_id,
            "outcome": status,
            "temperature": temperature,
            "email_captured": email,
            "sms_sent": sms_sent,
            "next_followup_days": followup_days,
        }), 200

    except Exception as e:
        logger.exception(f"Webhook error: {str(e)}")
        return jsonify({"error": str(e)}), 500


@app.route("/webhook/test", methods=["GET"])
def test_endpoint():
    """Health check"""
    return jsonify({
        "status": "ok",
        "service": "Nation Guard Insurance - Bland.ai Webhook Handler v2",
        "timestamp": datetime.now().isoformat(),
        "sms_configured": bool(TWILIO_ACCOUNT_SID),
        "sms_from": TWILIO_FROM_NUMBER,
        "application_link": APPLICATION_LINK,
    })


@app.route("/webhook/sms-test", methods=["POST"])
def sms_test():
    """
    Test SMS sending manually.
    POST: {"phone": "+13601234567", "name": "John", "language": "english"}
    """
    data = request.json or {}
    phone = data.get("phone")
    name = data.get("name", "there")
    language = data.get("language", "english")

    if not phone:
        return jsonify({"error": "phone required"}), 400

    sent = send_sms(phone, name, language)
    return jsonify({"sent": sent, "to": phone, "name": name, "language": language})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    print(f"Starting Nation Guard webhook on port {port}")
    print(f"SMS from: {TWILIO_FROM_NUMBER}")
    print(f"Application link: {APPLICATION_LINK}")
    app.run(host="0.0.0.0", port=port, debug=False)
