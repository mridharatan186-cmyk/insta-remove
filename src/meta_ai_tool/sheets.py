"""Google Sheets Apps Script template and HTTP client helpers."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

GOOGLE_APPS_SCRIPT = r'''const HEADERS = ["Number", "New Password", "2FA", "Time", "Insta Status", "2FA Status", "Details"];

function getOrCreateSheet_(ss, name, renameFirstIfDefault) {
  let sheet = ss.getSheetByName(name);
  if (!sheet && renameFirstIfDefault) {
    const first = ss.getSheets()[0];
    if (first && (first.getName() === "Sheet1" || first.getName() === "Sheet 1")) {
      first.setName(name);
      sheet = first;
    }
  }
  if (!sheet) {
    sheet = ss.insertSheet(name);
  }
  if (sheet.getLastRow() === 0) {
    sheet.appendRow(HEADERS);
    sheet.getRange(1, 1, 1, HEADERS.length).setFontWeight("bold");
    sheet.setFrozenRows(1);
  }
  return sheet;
}

function doGet() {
  return ContentService
    .createTextOutput(JSON.stringify({ ok: true, status: "connected" }))
    .setMimeType(ContentService.MimeType.JSON);
}

function doPost(e) {
  const lock = LockService.getScriptLock();
  lock.waitLock(15000);
  try {
    const raw = (e && e.postData && e.postData.contents) ? e.postData.contents : "{}";
    const data = JSON.parse(raw);
    const ss = SpreadsheetApp.getActiveSpreadsheet();

    // Ensure all status sheets exist with renamed tabs at the bottom.
    const allSheet = getOrCreateSheet_(ss, "All Accounts", true);
    const removedSheet = getOrCreateSheet_(ss, "Insta Removed", false);
    const notFoundSheet = getOrCreateSheet_(ss, "Insta Not Found", false);
    const old2faSheet = getOrCreateSheet_(ss, "Old 2FA OK", false);
    const new2faSheet = getOrCreateSheet_(ss, "New 2FA OK", false);
    const errorSheet = getOrCreateSheet_(ss, "Errors", false);

    if (data.action === "test") {
      return ContentService
        .createTextOutput(JSON.stringify({ ok: true, message: "Sheets ready" }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    const row = [
      data.number || "",
      data.new_password || "",
      data.two_fa || "",
      data.time || new Date().toISOString(),
      data.insta_status || "",
      data.two_fa_status || "",
      data.details || ""
    ];

    const instaStatus = String(data.insta_status || "").toLowerCase();
    const twoFaStatus = String(data.two_fa_status || "").toLowerCase();
    const details = String(data.details || "").toLowerCase();
    const isOk = data.is_ok !== false && !instaStatus.includes("error") && !details.includes("✗");

    if (!isOk) {
      errorSheet.appendRow(row);
      return ContentService
        .createTextOutput(JSON.stringify({ ok: true }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    allSheet.appendRow(row);

    if (instaStatus.includes("removed")) {
      removedSheet.appendRow(row);
    } else if (instaStatus.includes("not found")) {
      notFoundSheet.appendRow(row);
    }

    if (twoFaStatus.includes("old 2fa")) {
      old2faSheet.appendRow(row);
    } else if (twoFaStatus.includes("new 2fa")) {
      new2faSheet.appendRow(row);
    }

    return ContentService
      .createTextOutput(JSON.stringify({ ok: true }))
      .setMimeType(ContentService.MimeType.JSON);
  } finally {
    lock.releaseLock();
  }
}
'''


def _post_json(sheet_url: str, payload: dict[str, Any], timeout_s: float = 25.0) -> dict[str, Any]:
    url = sheet_url.strip()
    if not url:
        raise ValueError("Google Sheet Web App URL is empty.")

    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "MetaAITool/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        raw = resp.read().decode("utf-8", errors="replace").strip()
        if not raw:
            return {"ok": True}
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"ok": resp.status < 400, "raw": raw}


def verify_google_sheet_connection(sheet_url: str) -> tuple[bool, str]:
    """Send a test payload to the Google Apps Script Web App URL."""
    try:
        data = _post_json(sheet_url, {"action": "test"})
        if data.get("ok"):
            return True, "Connected! Sheets created/ready."
        return False, f"Unexpected response: {data}"
    except (ValueError, urllib.error.URLError, TimeoutError) as exc:
        return False, str(exc)


def send_to_google_sheet(
    sheet_url: str,
    number: str,
    new_password: str,
    two_fa: str,
    time_str: str,
    insta_status: str,
    two_fa_status: str,
    details: str = "",
    is_ok: bool = True,
) -> tuple[bool, str]:
    """Post an account result row to the Google Apps Script Web App."""
    payload = {
        "action": "append",
        "number": number,
        "new_password": new_password,
        "two_fa": two_fa,
        "time": time_str,
        "insta_status": insta_status,
        "two_fa_status": two_fa_status,
        "details": details,
        "is_ok": is_ok,
    }
    try:
        data = _post_json(sheet_url, payload)
        return bool(data.get("ok", True)), ""
    except Exception as exc:
        return False, str(exc)
