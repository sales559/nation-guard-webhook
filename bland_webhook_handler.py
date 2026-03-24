#!/usr/bin/env python3
"""
Nation Guard Insurance - Bland.ai Post-Call Webhook Handler
Receives call completion data from Bland.ai and updates Airtable CRM.

This runs as a simple Flask server. Deploy on Railway, Render, or any server.
Bland.ai sends POST requests here after each call completes.

Usage:
    pip install flask requests
    python3 bland_webhook_handler.py

    Then set webhook URL in Bland.ai calls to: https://your-server.com/webhook/call-complete
"""

from flask import Flask, request, jsonify
from datetime import datetime, timedelta
import requests
import json
import os
import logging

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ============================================================
# CONFIGURATION
# ============================================================

AIRTABLE_TOKEN = os.environ.get("AIRTABLE_TOKEN", "")
AIRTABLE_BASE_ID = "appz0jpxZH1JAIvYA"
AIRTABLE_TABLE_ID = "tblBFosYnWkBjx6Yg"

# Airtable field IDs
FIELDS = {
    "outreach_status": "fld13J0esh5wQbgxa",
    "first_outreach_date": "fldI6Y3Jp2EhVswMZ",
    "last_contact_date": "fld87OFO8GY1qGPNI",
    "next_followup_date": "fldTQbi3xRPyQXAUT",
    "notes": "fldNYZNvYcE0BfudZ",
    "close_loss_reason": "fldTVSkDgLlxf8Ji2",
    "email": "fldPArA7YB9e2xD1o",
}

# Outreach Status values (from Airtable schema)
STATUS = {
    "new": "New - Not Contacted",
    "outreach_sent": "Outreach Sent",
    "replied": "Replied",
    "quote_requested": "Quote Requested",
    "quoted": "Quoted",
    "bound": "Bound",
    "lost": "Lost",
    "do_not_contact": "Do Not Contact",
}

AIRTABLE_HEADERS = {
    "Authorization": f"Bearer {AIRTABLE_TOKEN}",
    "Content-Type": "application/json",
}


# ============================================================
# CALL OUTCOME CLASSIFICATION
# ============================================================

def classify_call_outcome(call_data):
    """
    Analyze Bland.ai call data to determine the outcome.
    Returns: (status, notes, next_followup_days, loss_reason, captured_email)
    """
    transcript = call_data.get("concatenated_transcript", "").lower()
    call_length = call_data.get("call_length", 0)  # in seconds
    status_msg = call_data.get("status", "")
    end_reason = call_data.get("end_reason", "")

    # Extract any email mentioned in transcript
    import re
    email_pattern = r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}'
    emails_found = re.findall(email_pattern, call_data.get("concatenated_transcript", ""))
    captured_email = emails_found[0] if emails_found else None
    # Filter out our own email
    if captured_email and "nationguard" in captured_email.lower():
        captured_email = emails_found[1] if len(emails_found) > 1 else None

    # Classification logic based on call signals

    # 1. No answer / voicemail
    if call_length < 15 or status_msg in ("no-answer", "voicemail", "busy"):
        return (
            STATUS["outreach_sent"],
            f"AI call - no answer/VM ({end_reason}). Duration: {call_length}s",
            3,  # retry in 3 days
            None,
            None,
        )

    # 2. Email captured = Quote Requested (WIN)
    if captured_email:
        return (
            STATUS["quote_requested"],
            f"AI call - SUCCESS! Email captured: {captured_email}. Application to be sent. Duration: {call_length}s",
            2,  # follow up in 2 days to check if they filled out app
            None,
            captured_email,
        )

    # 3. Check transcript for key signals
    # Follow-up scheduled
    followup_signals = ["call back", "circle back", "follow up", "call me back",
                        "next month", "renewal", "try again", "reach out"]
    has_followup = any(sig in transcript for sig in followup_signals)

    # Hard no / do not contact
    dnc_signals = ["take me off", "don't call", "do not call", "stop calling",
                   "remove my number", "not interested at all"]
    has_dnc = any(sig in transcript for sig in dnc_signals)

    # Engaged but didn't convert
    engaged_signals = ["state farm", "farmers", "progressive", "allstate", "currently with",
                       "paying about", "employees", "workers comp", "general liability"]
    has_engagement = any(sig in transcript for sig in engaged_signals)

    # Human escalation requested
    human_signals = ["talk to a person", "real person", "keaton", "have someone call",
                     "talk to somebody"]
    has_human = any(sig in transcript for sig in human_signals)

    # Gatekeeper
    gatekeeper_signals = ["not here", "out on a job", "on a job site", "leave a message",
                          "take a message", "he's not", "she's not"]
    has_gatekeeper = any(sig in transcript for sig in gatekeeper_signals)

    # 4. Classify
    if has_dnc:
        return (
            STATUS["do_not_contact"],
            f"AI call - requested no further contact. Duration: {call_length}s",
            None,
            "Requested removal from call list",
            None,
        )

    if has_human:
        return (
            STATUS["replied"],
            f"AI call - requested human callback (Keaton). Duration: {call_length}s. NEEDS HUMAN FOLLOWUP.",
            0,  # today
            None,
            None,
        )

    if has_followup:
        # Try to figure out when
        followup_days = 30  # default
        if "next week" in transcript:
            followup_days = 7
        elif "couple weeks" in transcript or "two weeks" in transcript:
            followup_days = 14
        elif "next month" in transcript or "month" in transcript:
            followup_days = 30
        elif "few months" in transcript or "couple months" in transcript:
            followup_days = 60
        elif "6 months" in transcript or "six months" in transcript:
            followup_days = 180

        return (
            STATUS["replied"],
            f"AI call - follow-up scheduled (~{followup_days} days). Duration: {call_length}s",
            followup_days,
            None,
            None,
        )

    if has_engagement:
        return (
            STATUS["replied"],
            f"AI call - engaged but didn't convert. Discussed coverage details. Duration: {call_length}s",
            7,  # retry in a week
            None,
            None,
        )

    if has_gatekeeper:
        return (
            STATUS["outreach_sent"],
            f"AI call - reached gatekeeper, owner unavailable. Duration: {call_length}s",
            1,  # retry tomorrow
            None,
            None,
        )

    # 5. Short call with no clear signal = probably declined
    if call_length < 60:
        return (
            STATUS["outreach_sent"],
            f"AI call - short call, no clear outcome. Duration: {call_length}s",
            7,  # retry in a week
            None,
            None,
        )

    # 6. Longer call but no email = interested but didn't convert
    return (
        STATUS["replied"],
        f"AI call - had conversation but didn't capture email. Duration: {call_length}s. Review transcript for follow-up.",
        3,
        None,
        None,
    )


# ============================================================
# AIRTABLE UPDATE
# ============================================================

def update_airtable_record(record_id, status, notes, next_followup_days, loss_reason, captured_email):
    """Update the Airtable record with call outcome data."""

    today = datetime.now().strftime("%Y-%m-%d")

    fields = {
        FIELDS["outreach_status"]: status,
        FIELDS["last_contact_date"]: today,
        FIELDS["notes"]: notes,
    }

    # Set first outreach date if this is the first call
    fields[FIELDS["first_outreach_date"]] = today  # Airtable won't overwrite if already set... actually it will. Handle in logic.

    if next_followup_days is not None:
        followup_date = (datetime.now() + timedelta(days=next_followup_days)).strftime("%Y-%m-%d")
        fields[FIELDS["next_followup_date"]] = followup_date

    if loss_reason:
        fields[FIELDS["close_loss_reason"]] = loss_reason

    if captured_email:
        fields[FIELDS["email"]] = captured_email

    url = f"https://api.airtable.com/v0/{AIRTABLE_BASE_ID}/{AIRTABLE_TABLE_ID}/{record_id}"

    payload = {"fields": fields}

    logger.info(f"Updating Airtable record {record_id}: status={status}")

    resp = requests.patch(url, headers=AIRTABLE_HEADERS, json=payload)

    if resp.status_code == 200:
        logger.info(f"Successfully updated record {record_id}")
        return True
    else:
        logger.error(f"Failed to update record {record_id}: {resp.status_code} {resp.text}")
        return False


# ============================================================
# WEBHOOK ENDPOINT
# ============================================================

@app.route("/webhook/call-complete", methods=["POST"])
def handle_call_complete():
    """
    Receives POST from Bland.ai when a call completes.

    Bland.ai sends call data including:
    - call_id, status, call_length
    - concatenated_transcript
    - metadata (includes our airtable_record_id)
    - variables, pathway info
    """
    try:
        call_data = request.json

        if not call_data:
            return jsonify({"error": "No data received"}), 400

        call_id = call_data.get("call_id", "unknown")
        logger.info(f"Received webhook for call {call_id}")

        # Get the Airtable record ID from metadata
        metadata = call_data.get("metadata", {})
        record_id = metadata.get("airtable_record_id")

        if not record_id:
            logger.warning(f"No airtable_record_id in metadata for call {call_id}")
            return jsonify({"status": "skipped", "reason": "no record_id"}), 200

        # Classify the call outcome
        status, notes, followup_days, loss_reason, email = classify_call_outcome(call_data)

        # Append call ID to notes for reference
        notes = f"{notes}\nBland.ai Call ID: {call_id}"

        # Update Airtable
        success = update_airtable_record(
            record_id, status, notes, followup_days, loss_reason, email
        )

        return jsonify({
            "status": "success" if success else "error",
            "call_id": call_id,
            "record_id": record_id,
            "outcome": status,
            "email_captured": email,
            "next_followup_days": followup_days,
        }), 200

    except Exception as e:
        logger.error(f"Webhook error: {str(e)}")
        return jsonify({"error": str(e)}), 500


@app.route("/webhook/test", methods=["GET"])
def test_endpoint():
    """Health check endpoint"""
    return jsonify({
        "status": "ok",
        "service": "Nation Guard Insurance - Bland.ai Webhook Handler",
        "timestamp": datetime.now().isoformat(),
    })


@app.route("/webhook/simulate", methods=["POST"])
def simulate_call():
    """
    Simulate a call outcome for testing.
    Send JSON with: record_id, scenario (won, lost, followup, gatekeeper, voicemail, human)
    """
    data = request.json or {}
    record_id = data.get("record_id")
    scenario = data.get("scenario", "won")

    if not record_id:
        return jsonify({"error": "record_id required"}), 400

    scenarios = {
        "won": {
            "concatenated_transcript": "...yeah send it to mike at pnwelectric dot com...great and this is mike with pacific northwest electric right yeah thats right...",
            "call_length": 180,
            "status": "completed",
            "metadata": {"airtable_record_id": record_id},
            "call_id": "test_won_001",
        },
        "lost": {
            "concatenated_transcript": "not interested please don't call again take me off your list",
            "call_length": 25,
            "status": "completed",
            "metadata": {"airtable_record_id": record_id},
            "call_id": "test_lost_001",
        },
        "followup": {
            "concatenated_transcript": "yeah maybe call me back in a couple months my renewal is in june so reach out before then",
            "call_length": 120,
            "status": "completed",
            "metadata": {"airtable_record_id": record_id},
            "call_id": "test_followup_001",
        },
        "gatekeeper": {
            "concatenated_transcript": "hes not here right now out on a job site try calling back tomorrow morning",
            "call_length": 45,
            "status": "completed",
            "metadata": {"airtable_record_id": record_id},
            "call_id": "test_gatekeeper_001",
        },
        "voicemail": {
            "concatenated_transcript": "",
            "call_length": 8,
            "status": "voicemail",
            "metadata": {"airtable_record_id": record_id},
            "call_id": "test_vm_001",
        },
        "human": {
            "concatenated_transcript": "i want to talk to a real person can you have someone call me back this is too much over the phone have keaton call me",
            "call_length": 90,
            "status": "completed",
            "metadata": {"airtable_record_id": record_id},
            "call_id": "test_human_001",
        },
    }

    if scenario not in scenarios:
        return jsonify({"error": f"Unknown scenario. Options: {list(scenarios.keys())}"}), 400

    # Classify it
    call_data = scenarios[scenario]
    status, notes, followup_days, loss_reason, email = classify_call_outcome(call_data)

    return jsonify({
        "scenario": scenario,
        "classified_as": status,
        "notes": notes,
        "next_followup_days": followup_days,
        "loss_reason": loss_reason,
        "email_captured": email,
        "would_update_record": record_id,
    })


# ============================================================
# STANDALONE CLASSIFICATION TEST
# ============================================================

def test_classification():
    """Test the classification logic without a server"""
    test_cases = [
        {
            "name": "WIN - Email captured",
            "data": {
                "concatenated_transcript": "yeah send it to mike@pnwelectric.com that sounds great",
                "call_length": 180,
                "status": "completed",
            },
            "expected_status": STATUS["quote_requested"],
        },
        {
            "name": "LOST - Do not contact",
            "data": {
                "concatenated_transcript": "not interested please don't call me again take me off your list",
                "call_length": 20,
                "status": "completed",
            },
            "expected_status": STATUS["do_not_contact"],
        },
        {
            "name": "FOLLOWUP - Call back later",
            "data": {
                "concatenated_transcript": "yeah maybe call me back in a couple months before my renewal",
                "call_length": 90,
                "status": "completed",
            },
            "expected_status": STATUS["replied"],
        },
        {
            "name": "GATEKEEPER - Owner not available",
            "data": {
                "concatenated_transcript": "he's not here right now out on a job site",
                "call_length": 30,
                "status": "completed",
            },
            "expected_status": STATUS["outreach_sent"],
        },
        {
            "name": "VOICEMAIL - No answer",
            "data": {
                "concatenated_transcript": "",
                "call_length": 5,
                "status": "no-answer",
            },
            "expected_status": STATUS["outreach_sent"],
        },
        {
            "name": "HUMAN - Wants Keaton callback",
            "data": {
                "concatenated_transcript": "I'd rather talk to a real person have keaton call me",
                "call_length": 60,
                "status": "completed",
            },
            "expected_status": STATUS["replied"],
        },
        {
            "name": "ENGAGED - Discussed coverage but no email",
            "data": {
                "concatenated_transcript": "yeah we're currently with state farm paying about 5 grand for general liability got 8 employees",
                "call_length": 150,
                "status": "completed",
            },
            "expected_status": STATUS["replied"],
        },
    ]

    print("=" * 60)
    print("CLASSIFICATION TEST RESULTS")
    print("=" * 60)

    passed = 0
    for tc in test_cases:
        status, notes, followup, loss, email = classify_call_outcome(tc["data"])
        ok = status == tc["expected_status"]
        passed += ok

        print(f"\n  {'✅' if ok else '❌'} {tc['name']}")
        print(f"     Status: {status}")
        print(f"     Notes: {notes}")
        if followup is not None:
            print(f"     Follow-up: {followup} days")
        if email:
            print(f"     Email: {email}")
        if loss:
            print(f"     Loss reason: {loss}")
        if not ok:
            print(f"     EXPECTED: {tc['expected_status']}")

    print(f"\n  RESULT: {passed}/{len(test_cases)} passed")
    return passed == len(test_cases)


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        # Run classification tests
        test_classification()
    else:
        # Start the webhook server
        port = int(os.environ.get("PORT", 5000))
        print(f"Starting webhook handler on port {port}")
        print(f"Webhook URL: http://localhost:{port}/webhook/call-complete")
        print(f"Test URL: http://localhost:{port}/webhook/test")
        print(f"Simulate URL: POST http://localhost:{port}/webhook/simulate")
        app.run(host="0.0.0.0", port=port, debug=True)
