const FW_LABEL_WAITING = "FrontierWork/Waiting-Gmail";
const FW_LABEL_SHARED = "FrontierWork/Shared";
const FW_LABEL_NEEDS_HUMAN = "FrontierWork/Needs-Human";
const FW_REF_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
const FW_REF_LEN = 10;
const FW_MAX_RETRY_REPLIES = 1;
const FW_SUBJECT_RE = /\[FrontierWork\s+#(\d+)\s*[·•\-]\s*([A-Z0-9]{8,12})\]/i;
const FW_EMAIL_RE = /[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}/g;
const FW_SINGLE_EMAIL_RE = /^<?\s*([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})\s*>?$/;

function getConfig_() {
  const props = PropertiesService.getScriptProperties();
  const rootFolderId = (props.getProperty("ROOT_FOLDER_ID") || "").trim();
  const secret = (props.getProperty("FW_SECRET") || "").trim();
  const maintainerEmails = (props.getProperty("MAINTAINER_EMAILS") || "")
    .split(",")
    .map(function (s) { return s.trim().toLowerCase(); })
    .filter(Boolean);
  const proposalSheetId = (props.getProperty("PROPOSAL_SHEET_ID") || "").trim();
  const maintainerContact = (props.getProperty("MAINTAINER_CONTACT") || "jeffzhizhouw@hkust-gz.edu.cn").trim();
  const senderName = (props.getProperty("SENDER_NAME") || "FrontierWork Maintainers").trim();
  return {
    rootFolderId: rootFolderId,
    secret: secret,
    maintainerEmails: maintainerEmails,
    proposalSheetId: proposalSheetId,
    maintainerContact: maintainerContact,
    senderName: senderName,
  };
}

function timingSafeEqual_(a, b) {
  const sa = String(a || "");
  const sb = String(b || "");
  if (!sa || !sb || sa.length !== sb.length) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < sa.length; i++) {
    diff |= sa.charCodeAt(i) ^ sb.charCodeAt(i);
  }
  return diff === 0;
}

function clipUtf8_(value, maxBytes) {
  const text = String(value || "").trim();
  if (!text) {
    return "";
  }
  let out = "";
  let used = 0;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    const code = text.charCodeAt(i);
    const bytes = code <= 0x7f ? 1 : (code <= 0x7ff ? 2 : 3);
    if (used + bytes > maxBytes) {
      break;
    }
    out += ch;
    used += bytes;
  }
  return out;
}

function maskEmail_(email) {
  const clean = String(email || "").trim().toLowerCase();
  const at = clean.indexOf("@");
  if (at <= 0) {
    return "";
  }
  const local = clean.slice(0, at);
  const domain = clean.slice(at + 1);
  const prefix = local.length <= 2 ? local[0] : local.slice(0, 2);
  return prefix + "***@" + domain;
}

function generateRefCode_() {
  let out = "";
  const bytes = Utilities.computeDigest(
    Utilities.DigestAlgorithm.SHA_256,
    Utilities.getUuid() + ":" + String(Date.now()) + ":" + String(Math.random())
  );
  for (let i = 0; i < FW_REF_LEN; i++) {
    const b = (bytes[i % bytes.length] + 256) % 256;
    out += FW_REF_ALPHABET[b % FW_REF_ALPHABET.length];
  }
  return out;
}

function sanitizeSlug_(slug, fallbackIssue) {
  const clean = String(slug || "")
    .toLowerCase()
    .replace(/[^a-z0-9\-]+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-|-$/g, "")
    .slice(0, 36);
  return clean || ("task-" + String(fallbackIssue));
}

function jsonOut_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

function escapeQuery_(val) {
  return String(val || "").replace(/\\/g, "\\\\").replace(/'/g, "\\'");
}

function findIssueFolder_(rootFolderId, issueNumber) {
  const q = [
    "'" + escapeQuery_(rootFolderId) + "' in parents",
    "mimeType = 'application/vnd.google-apps.folder'",
    "trashed = false",
    "appProperties has { key='fw_issue' and value='" + escapeQuery_(String(issueNumber)) + "' }",
  ].join(" and ");
  const res = Drive.Files.list({
    q: q,
    fields: "files(id,name,appProperties,parents)",
    pageSize: 5,
  });
  const files = (res && res.files) || [];
  return files.length ? files[0] : null;
}

function ensureReadmeFile_(folderId, issueNumber, folderName, track) {
  const q = [
    "'" + escapeQuery_(folderId) + "' in parents",
    "name = 'README_UPLOAD.txt'",
    "trashed = false",
  ].join(" and ");
  const existing = Drive.Files.list({ q: q, fields: "files(id)", pageSize: 1 });
  if (existing && existing.files && existing.files.length > 0) {
    return;
  }
  const lines = [
    "FrontierWork Private Intake Folder — Proposal #" + issueNumber + " (" + folderName + ")",
    "========================================================================",
    "",
    "Please drag and drop your desensitized files, .zip/.tar.zst archives, or directories here.",
    "",
  ];
  if (track === "track-a") {
    lines.push(
      "Track A (Independent Engineering):",
      "- Drop admit.tar.zst + manifest.json (from cache/data/<task-id>/) here if you prefer",
      "  not to create a personal private Hugging Face staging repo.",
      "- Push runtime.tar.zst to frontierwork/frontierwork-data via sync.py --tier runtime.",
      "- Guide: https://frontierwork.github.io/blog/engineering-guide/"
    );
  } else {
    lines.push(
      "Track B (Domain Expert Co-Creation):",
      "- before/ : starting project directory (before your changes)",
      "- after/  : finished project directory (optional if only before/ exists; strongly recommended)",
      "- task.md : short task brief & plain-language acceptance criteria",
      "- Guide & template: https://frontierwork.github.io/blog/track-b-guide/"
    );
  }
  lines.push(
    "",
    "Pre-Upload Privacy Checklist:",
    "- Remove credentials, API keys, tokens, personal emails/phones/addresses, internal hosts/IPs.",
    "- Remove .git/, .DS_Store, __pycache__/, *.FCBak, *.blend1, and host absolute paths.",
    "- Inspect CAD/BIM/Office/PDF embedded metadata (DXF $LASTSAVEDBY, XML/SVG, title blocks, XMP).",
    "- Full policy: https://frontierwork.github.io/blog/data-and-reference-access/",
    "",
    "External folder access is automatically revoked once this task lands or closes."
  );
  const blob = Utilities.newBlob(lines.join("\n") + "\n", "text/plain", "README_UPLOAD.txt");
  Drive.Files.create({ name: "README_UPLOAD.txt", parents: [folderId] }, blob);
}

function updateFolderAppProperties_(folderId, updates) {
  const safe = {};
  const keys = Object.keys(updates || {});
  for (let i = 0; i < keys.length; i++) {
    const k = keys[i];
    const clipped = clipUtf8_(updates[k], 96);
    if (clipped) {
      safe[k] = clipped;
    }
  }
  if (Object.keys(safe).length > 0) {
    Drive.Files.update({ appProperties: safe }, folderId);
  }
}

function grantDriveWriter_(folderId, email, ownerEmail) {
  const clean = String(email || "").trim().toLowerCase();
  if (!clean || !FW_SINGLE_EMAIL_RE.test(clean)) {
    return { ok: false, reason: "invalid_email" };
  }
  if (ownerEmail && clean === String(ownerEmail).trim().toLowerCase()) {
    return { ok: true, alreadyOwner: true };
  }
  try {
    Drive.Permissions.create(
      { type: "user", role: "writer", emailAddress: clean },
      folderId,
      { sendNotificationEmail: false }
    );
    return { ok: true };
  } catch (err) {
    const msg = String(err && err.message ? err.message : err);
    return { ok: false, reason: msg };
  }
}

function lookupEmailFromSheet_(sheetId, issueNumber, proposalTitle) {
  if (!sheetId) {
    return { email: "", name: "" };
  }
  try {
    const ss = SpreadsheetApp.openById(sheetId);
    const sheets = ss.getSheets();
    const normTitle = String(proposalTitle || "")
      .replace(/^\[Proposal\]\s*/i, "")
      .trim()
      .toLowerCase();
    for (let s = 0; s < sheets.length; s++) {
      const values = sheets[s].getDataRange().getValues();
      if (!values || values.length < 2) {
        continue;
      }
      const headers = values[0].map(function (h) { return String(h || "").trim().toLowerCase(); });
      let emailCol = -1;
      let nameCol = -1;
      let issueCol = -1;
      let titleCol = -1;
      for (let c = 0; c < headers.length; c++) {
        const h = headers[c];
        if (emailCol < 0 && h.indexOf("email") >= 0) emailCol = c;
        if (nameCol < 0 && (h === "name" || h.indexOf("full name") >= 0 || h.indexOf("author") >= 0)) nameCol = c;
        if (issueCol < 0 && (h.indexOf("issue") >= 0 && (h.indexOf("#") >= 0 || h.indexOf("number") >= 0 || h.indexOf("url") >= 0))) issueCol = c;
        if (titleCol < 0 && h.indexOf("title") >= 0) titleCol = c;
      }
      if (emailCol < 0) {
        continue;
      }
      for (let r = values.length - 1; r >= 1; r--) {
        const row = values[r];
        let matched = false;
        if (issueCol >= 0) {
          const cell = String(row[issueCol] || "").trim();
          if (cell === String(issueNumber) || cell.indexOf("/issues/" + issueNumber) >= 0 || cell === "#" + issueNumber) {
            matched = true;
          }
        }
        if (!matched && titleCol >= 0 && normTitle) {
          const t = String(row[titleCol] || "").trim().toLowerCase();
          if (t && (t === normTitle || normTitle.indexOf(t) >= 0 || t.indexOf(normTitle) >= 0)) {
            matched = true;
          }
        }
        if (matched) {
          const foundEmail = String(row[emailCol] || "").trim();
          const foundName = nameCol >= 0 ? String(row[nameCol] || "").trim() : "";
          if (foundEmail) {
            return { email: foundEmail, name: foundName };
          }
        }
      }
    }
  } catch (err) {
    Logger.log("Sheet fallback lookup failed: " + err);
  }
  return { email: "", name: "" };
}

function getOrCreateLabel_(name) {
  const existing = GmailApp.getUserLabelByName(name);
  return existing || GmailApp.createLabel(name);
}

function buildTrackInstructions_(track) {
  if (track === "track-a") {
    return [
      "What to upload (drag and drop files or .zip/.tar.zst archives directly):",
      "- If you prefer not to set up a personal private Hugging Face staging repo, drag your",
      "  reference bundle (admit.tar.zst + manifest.json from cache/data/<task-id>/) here.",
      "- Push runtime.tar.zst via `sync.py push tasks/<task-id> --tier runtime` as usual.",
      "  Guide: https://frontierwork.github.io/blog/engineering-guide/",
    ].join("\n");
  }
  return [
    "What to upload (drag and drop files, .zip/.tar.zst archives, or folders directly):",
    "- before/ — your starting project directory (before your changes)",
    "- after/  — your finished project directory (optional if you only have before/, strongly recommended)",
    "- task.md — short task brief & plain-language acceptance criteria",
    "  Guide & template: https://frontierwork.github.io/blog/track-b-guide/",
  ].join("\n");
}

function buildPrivacyFooter_(maintainerContact) {
  return [
    "Quick privacy reminder before uploading:",
    "Please scrub credentials, personal contact info, internal hostnames, .git/, editor backups,",
    "and embedded metadata (CAD/BIM/Office XML, PDF title blocks/XMP) before dropping files in.",
    "Full checklist & reference-access policy:",
    "https://frontierwork.github.io/blog/data-and-reference-access/",
    "",
    "Access & privacy:",
    "This folder is private to you, your paired FrontierWork engineer, and maintainers. Finished",
    "reference files are stored in our manual-gated frontierwork/frontierwork-reference repo",
    "(never exposed during ordinary evaluation or used for training), and external folder access",
    "is automatically revoked once the task lands or closes.",
    "",
    "Reply to this email, contact " + maintainerContact + ", or reach out on Discord if you have any questions.",
    "",
    "Best,",
    "FrontierWork Maintainers",
  ].join("\n");
}

function sendAccessGrantedEmail_(params) {
  const greeting = params.authorName ? ("Hi " + params.authorName + ",") : "Hi,";
  const folderUrl = "https://drive.google.com/drive/folders/" + params.folderId;
  const intro = params.isFollowUp
    ? [
        "Access granted! Your private Google Drive upload folder for FrontierWork proposal #" + params.issueNumber,
        "is now shared with " + params.grantedEmail + ":",
      ]
    : [
        "Your FrontierWork task proposal (#" + params.issueNumber + ': "' + params.title + '") has been approved!',
        "GitHub Issue: " + params.issueUrl,
        "",
        "We have created a private Google Drive upload folder for this task and granted edit access to " + params.grantedEmail + ":",
      ];
  const body = [
    greeting,
    "",
    intro.join("\n"),
    folderUrl + "  (folder: " + params.folderName + ")",
    "",
    buildTrackInstructions_(params.track),
    "",
    buildPrivacyFooter_(params.maintainerContact),
  ].join("\n");

  const opts = { name: params.senderName };
  if (params.ccEmail && params.ccEmail.toLowerCase() !== params.grantedEmail.toLowerCase()) {
    opts.cc = params.ccEmail;
  }
  GmailApp.sendEmail(params.grantedEmail, params.subject, body, opts);
}

function sendRequestGmailEmail_(params) {
  const greeting = params.authorName ? ("Hi " + params.authorName + ",") : "Hi,";
  const subject = "[FrontierWork #" + params.issueNumber + " · " + params.refCode + "] Private Upload Folder Ready — Reply with your Gmail";
  const body = [
    greeting,
    "",
    "Your FrontierWork task proposal (#" + params.issueNumber + ': "' + params.title + '") has been approved!',
    "GitHub Issue: " + params.issueUrl,
    "",
    "We created a private Google Drive upload folder (" + params.folderName + ") for your task files,",
    "but " + params.registeredEmail + " is not linked to a Google Account.",
    "",
    "Please reply directly to this email with ONLY the Gmail / Google Account email address",
    "you want us to grant access to (for example: yourname@gmail.com).",
    "",
    "Do not include other text if possible—access will be granted automatically within ~5 minutes,",
    "and we will email the private folder link and upload instructions right away.",
    "",
    "Best,",
    "FrontierWork Maintainers",
  ].join("\n");

  GmailApp.sendEmail(params.registeredEmail, subject, body, { name: params.senderName });
  Utilities.sleep(1500);
  const threads = GmailApp.search('in:sent subject:"[FrontierWork #' + params.issueNumber + " · " + params.refCode + ']"', 0, 5);
  if (threads && threads.length > 0) {
    threads[0].addLabel(getOrCreateLabel_(FW_LABEL_WAITING));
    return threads[0].getId();
  }
  return "";
}

function stripQuotedReply_(plainBody) {
  const rawLines = String(plainBody || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n");
  const kept = [];
  for (let i = 0; i < rawLines.length; i++) {
    const line = rawLines[i];
    const trimmed = line.trim();
    if (
      /^On .+wrote:\s*$/i.test(trimmed) ||
      /^在 .+写道[:：]\s*$/.test(trimmed) ||
      /^-{2,}\s*Original Message\s*-{2,}$/i.test(trimmed) ||
      /^-{2,}\s*原始邮件\s*-{2,}$/.test(trimmed) ||
      /^From:\s+.+$/i.test(trimmed) ||
      /^发件人[:：]\s*.+$/.test(trimmed) ||
      /^--\s*$/.test(line)
    ) {
      break;
    }
    if (trimmed.indexOf(">") === 0) {
      continue;
    }
    kept.push(line);
  }
  return kept.join("\n").trim();
}

function extractReplyEmail_(plainBody, ownerEmail, registeredEmail) {
  const own = String(ownerEmail || "").trim().toLowerCase();
  const reg = String(registeredEmail || "").trim().toLowerCase();
  const cleaned = stripQuotedReply_(plainBody);
  if (!cleaned) {
    return { ok: false, reason: "no_email", email: "" };
  }
  const nonEmptyLines = cleaned
    .split("\n")
    .map(function (l) { return l.trim(); })
    .filter(Boolean);
  if (nonEmptyLines.length > 0) {
    const firstMatch = nonEmptyLines[0].match(FW_SINGLE_EMAIL_RE);
    if (firstMatch) {
      const candidate = firstMatch[1].toLowerCase();
      if (candidate !== own) {
        return { ok: true, email: candidate, reason: "first_line" };
      }
    }
  }
  const matches = cleaned.match(FW_EMAIL_RE) || [];
  const unique = [];
  const seen = {};
  for (let i = 0; i < matches.length; i++) {
    const m = matches[i].toLowerCase();
    if (m === own || m === reg || seen[m]) {
      continue;
    }
    seen[m] = true;
    unique.push(m);
  }
  if (unique.length === 1) {
    return { ok: true, email: unique[0], reason: "single_match" };
  }
  if (unique.length > 1) {
    return { ok: false, reason: "multiple_emails", email: "" };
  }
  return { ok: false, reason: "no_email", email: "" };
}

function extractSenderEmail_(fromHeader) {
  const matches = String(fromHeader || "").match(FW_EMAIL_RE) || [];
  return matches.length ? matches[matches.length - 1].toLowerCase() : "";
}

function handleProvision_(payload, cfg) {
  const issueNumber = parseInt(payload.issue_number, 10);
  if (!issueNumber || issueNumber <= 0) {
    return { ok: false, error: "invalid_issue_number" };
  }
  const title = String(payload.title || ("Proposal #" + issueNumber)).replace(/^\[Proposal\]\s*/i, "").trim();
  const slug = sanitizeSlug_(payload.slug || title, issueNumber);
  const track = String(payload.track || "track-b").toLowerCase() === "track-a" ? "track-a" : "track-b";
  const issueUrl = String(payload.issue_url || ("https://github.com/frontierwork/frontierwork/issues/" + issueNumber)).trim();
  let authorName = String(payload.author_name || "").trim();
  let authorEmail = String(payload.author_email || "").trim().toLowerCase();

  if (!authorEmail && cfg.proposalSheetId) {
    const fallback = lookupEmailFromSheet_(cfg.proposalSheetId, issueNumber, title);
    if (fallback.email) authorEmail = fallback.email.toLowerCase();
    if (!authorName && fallback.name) authorName = fallback.name;
  }

  const ownerEmail = Session.getActiveUser().getEmail().toLowerCase();
  const folderName = "issue-" + issueNumber + "-" + slug;
  let folder = findIssueFolder_(cfg.rootFolderId, issueNumber);
  if (!folder) {
    const initProps = {
      fw_issue: String(issueNumber),
      fw_slug: clipUtf8_(slug, 40),
      fw_track: track,
      fw_title: clipUtf8_(title, 70),
      fw_status: "created",
      fw_attempts: "0",
    };
    if (authorName) initProps.fw_author = clipUtf8_(authorName, 60);
    if (authorEmail) initProps.fw_reg_email = clipUtf8_(authorEmail, 80);
    const created = Drive.Files.create({
      name: folderName,
      mimeType: "application/vnd.google-apps.folder",
      parents: [cfg.rootFolderId],
      appProperties: initProps,
    });
    folder = { id: created.id, name: created.name || folderName, appProperties: initProps };
  }

  const folderId = folder.id;
  const actualName = folder.name || folderName;
  const existingProps = folder.appProperties || {};
  ensureReadmeFile_(folderId, issueNumber, actualName, track);

  const extraEmails = (payload.engineer_emails || []).concat(cfg.maintainerEmails);
  for (let i = 0; i < extraEmails.length; i++) {
    grantDriveWriter_(folderId, extraEmails[i], ownerEmail);
  }

  if (!authorEmail) {
    updateFolderAppProperties_(folderId, { fw_status: "needs_human" });
    return { ok: true, status: "no_email", folder_name: actualName };
  }

  if (existingProps.fw_status === "shared" && existingProps.fw_granted) {
    return {
      ok: true,
      status: "already_shared",
      folder_name: actualName,
      masked_email: maskEmail_(existingProps.fw_granted),
    };
  }

  if (existingProps.fw_status === "waiting_gmail" && existingProps.fw_ref) {
    return {
      ok: true,
      status: "waiting_gmail",
      folder_name: actualName,
      masked_email: maskEmail_(authorEmail),
    };
  }

  const grantRes = grantDriveWriter_(folderId, authorEmail, ownerEmail);
  if (grantRes.ok) {
    updateFolderAppProperties_(folderId, {
      fw_reg_email: authorEmail,
      fw_granted: authorEmail,
      fw_status: "shared",
      fw_track: track,
      fw_author: authorName,
      fw_title: clipUtf8_(title, 70),
    });
    sendAccessGrantedEmail_({
      authorName: authorName,
      issueNumber: issueNumber,
      title: title,
      issueUrl: issueUrl,
      folderId: folderId,
      folderName: actualName,
      grantedEmail: authorEmail,
      track: track,
      subject: "[FrontierWork #" + issueNumber + "] Private Google Drive Upload Folder Ready",
      isFollowUp: false,
      maintainerContact: cfg.maintainerContact,
      senderName: cfg.senderName,
    });
    return {
      ok: true,
      status: "shared",
      folder_name: actualName,
      masked_email: maskEmail_(authorEmail),
    };
  }

  const refCode = generateRefCode_();
  const threadId = sendRequestGmailEmail_({
    authorName: authorName,
    issueNumber: issueNumber,
    title: title,
    issueUrl: issueUrl,
    folderName: actualName,
    registeredEmail: authorEmail,
    refCode: refCode,
    senderName: cfg.senderName,
  });
  updateFolderAppProperties_(folderId, {
    fw_reg_email: authorEmail,
    fw_ref: refCode,
    fw_status: "waiting_gmail",
    fw_attempts: "0",
    fw_thread: threadId,
    fw_track: track,
    fw_author: authorName,
    fw_title: clipUtf8_(title, 70),
  });
  return {
    ok: true,
    status: "waiting_gmail",
    folder_name: actualName,
    masked_email: maskEmail_(authorEmail),
  };
}

function handleRevoke_(payload, cfg) {
  const issueNumber = parseInt(payload.issue_number, 10);
  if (!issueNumber || issueNumber <= 0) {
    return { ok: false, error: "invalid_issue_number" };
  }
  const folder = findIssueFolder_(cfg.rootFolderId, issueNumber);
  if (!folder) {
    return { ok: true, status: "not_found", removed_count: 0 };
  }
  const folderId = folder.id;
  const keep = {};
  keep[Session.getActiveUser().getEmail().toLowerCase()] = true;
  cfg.maintainerEmails.forEach(function (e) { keep[e] = true; });

  const permsRes = Drive.Permissions.list(folderId, {
    fields: "permissions(id,emailAddress,role,type)",
  });
  const perms = (permsRes && permsRes.permissions) || [];
  let removed = 0;
  const removeFn = Drive.Permissions.remove || Drive.Permissions["delete"];
  for (let i = 0; i < perms.length; i++) {
    const p = perms[i];
    if (p.role === "owner") {
      continue;
    }
    const email = String(p.emailAddress || "").trim().toLowerCase();
    if (email && keep[email]) {
      continue;
    }
    try {
      removeFn.call(Drive.Permissions, folderId, p.id);
      removed += 1;
    } catch (err) {
      Logger.log("Permission remove failed on " + folderId + ": " + err);
    }
  }
  updateFolderAppProperties_(folderId, { fw_status: "revoked" });

  const props = folder.appProperties || {};
  if (props.fw_ref) {
    const waiting = GmailApp.getUserLabelByName(FW_LABEL_WAITING);
    if (waiting) {
      const threads = GmailApp.search('label:"' + FW_LABEL_WAITING + '" subject:"[FrontierWork #' + issueNumber + '"', 0, 5);
      for (let t = 0; t < threads.length; t++) {
        threads[t].removeLabel(waiting);
      }
    }
  }
  return { ok: true, status: "revoked", folder_name: folder.name, removed_count: removed };
}

function doPost(e) {
  const cfg = getConfig_();
  if (!cfg.rootFolderId || !cfg.secret) {
    return jsonOut_({ ok: false, error: "bridge_not_configured" });
  }
  let payload;
  try {
    payload = JSON.parse((e && e.postData && e.postData.contents) || "{}");
  } catch (err) {
    return jsonOut_({ ok: false, error: "invalid_json" });
  }
  if (!timingSafeEqual_(payload.secret, cfg.secret)) {
    return jsonOut_({ ok: false, error: "unauthorized" });
  }
  const lock = LockService.getScriptLock();
  lock.waitLock(15000);
  try {
    const action = String(payload.action || "").trim().toLowerCase();
    if (action === "provision") {
      return jsonOut_(handleProvision_(payload, cfg));
    }
    if (action === "revoke") {
      return jsonOut_(handleRevoke_(payload, cfg));
    }
    return jsonOut_({ ok: false, error: "unknown_action" });
  } catch (err) {
    return jsonOut_({ ok: false, error: String(err && err.message ? err.message : err) });
  } finally {
    lock.releaseLock();
  }
}

function processGmailReplies() {
  const cfg = getConfig_();
  if (!cfg.rootFolderId) {
    return;
  }
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) {
    return;
  }
  try {
    const ownerEmail = Session.getActiveUser().getEmail().toLowerCase();
    const waitingLabel = getOrCreateLabel_(FW_LABEL_WAITING);
    const sharedLabel = getOrCreateLabel_(FW_LABEL_SHARED);
    const humanLabel = getOrCreateLabel_(FW_LABEL_NEEDS_HUMAN);

    const seenThreads = {};
    const candidates = []
      .concat(GmailApp.search('label:"' + FW_LABEL_WAITING + '"', 0, 30))
      .concat(GmailApp.search('in:inbox is:unread subject:"[FrontierWork #"', 0, 30));

    for (let i = 0; i < candidates.length; i++) {
      const thread = candidates[i];
      const tid = thread.getId();
      if (seenThreads[tid]) {
        continue;
      }
      seenThreads[tid] = true;

      const subject = thread.getFirstMessageSubject() || "";
      const subjMatch = subject.match(FW_SUBJECT_RE);
      if (!subjMatch) {
        continue;
      }
      const issueNumber = parseInt(subjMatch[1], 10);
      const refCode = subjMatch[2].toUpperCase();
      const folder = findIssueFolder_(cfg.rootFolderId, issueNumber);
      if (!folder) {
        continue;
      }
      const props = folder.appProperties || {};
      if (props.fw_status !== "waiting_gmail" || !timingSafeEqual_(props.fw_ref, refCode)) {
        continue;
      }

      const messages = thread.getMessages();
      let latestIncoming = null;
      for (let m = messages.length - 1; m >= 0; m--) {
        const sender = extractSenderEmail_(messages[m].getFrom());
        if (sender && sender !== ownerEmail) {
          latestIncoming = messages[m];
          break;
        }
      }
      if (!latestIncoming) {
        continue;
      }
      const msgId = latestIncoming.getId();
      if (props.fw_last_msg_id && props.fw_last_msg_id === msgId) {
        continue;
      }

      const replySender = extractSenderEmail_(latestIncoming.getFrom());
      const regEmail = String(props.fw_reg_email || "").trim().toLowerCase();
      const extracted = extractReplyEmail_(latestIncoming.getPlainBody(), ownerEmail, regEmail);
      const attempts = parseInt(props.fw_attempts || "0", 10) || 0;
      const reSubject = /^Re:/i.test(subject) ? subject : ("Re: " + subject);

      if (extracted.ok) {
        const grantRes = grantDriveWriter_(folder.id, extracted.email, ownerEmail);
        if (grantRes.ok) {
          sendAccessGrantedEmail_({
            authorName: props.fw_author || "",
            issueNumber: issueNumber,
            title: props.fw_title || ("Proposal #" + issueNumber),
            issueUrl: "https://github.com/frontierwork/frontierwork/issues/" + issueNumber,
            folderId: folder.id,
            folderName: folder.name,
            grantedEmail: extracted.email,
            ccEmail: regEmail,
            track: props.fw_track || "track-b",
            subject: reSubject,
            isFollowUp: true,
            maintainerContact: cfg.maintainerContact,
            senderName: cfg.senderName,
          });
          updateFolderAppProperties_(folder.id, {
            fw_granted: extracted.email,
            fw_status: "shared",
            fw_last_msg_id: msgId,
          });
          thread.removeLabel(waitingLabel);
          thread.addLabel(sharedLabel);
          thread.markRead();
          continue;
        }
      }

      const nextAttempts = attempts + 1;
      if (nextAttempts <= FW_MAX_RETRY_REPLIES) {
        const candidateNote = extracted.ok
          ? ("the email address " + extracted.email + " is not linked to a Google Account")
          : "we could not find a single unambiguous Google Account email address in your reply";
        const greeting = props.fw_author ? ("Hi " + props.fw_author + ",") : "Hi,";
        const errBody = [
          greeting,
          "",
          "We couldn't automatically grant Google Drive access from your last reply (" + candidateNote + ").",
          "",
          "Please reply once more with ONLY a valid Gmail / Google Account email address on the first line",
          "(e.g., yourname@gmail.com), or contact " + cfg.maintainerContact + " for manual setup.",
          "",
          "Best,",
          "FrontierWork Maintainers",
        ].join("\n");
        const opts = { name: cfg.senderName };
        if (regEmail && regEmail !== replySender) {
          opts.cc = regEmail;
        }
        GmailApp.sendEmail(replySender || regEmail, reSubject, errBody, opts);
        updateFolderAppProperties_(folder.id, {
          fw_attempts: String(nextAttempts),
          fw_last_msg_id: msgId,
        });
        latestIncoming.markRead();
      } else {
        updateFolderAppProperties_(folder.id, {
          fw_status: "needs_human",
          fw_attempts: String(nextAttempts),
          fw_last_msg_id: msgId,
        });
        thread.removeLabel(waitingLabel);
        thread.addLabel(humanLabel);
      }
    }
  } finally {
    lock.releaseLock();
  }
}

function manualGrant(issueNumber, gmailAddress) {
  const cfg = getConfig_();
  const ownerEmail = Session.getActiveUser().getEmail().toLowerCase();
  const folder = findIssueFolder_(cfg.rootFolderId, issueNumber);
  if (!folder) {
    throw new Error("Folder not found for issue #" + issueNumber);
  }
  const cleanEmail = String(gmailAddress || "").trim().toLowerCase();
  const res = grantDriveWriter_(folder.id, cleanEmail, ownerEmail);
  if (!res.ok) {
    throw new Error("Failed to grant access to " + cleanEmail + ": " + res.reason);
  }
  const props = folder.appProperties || {};
  sendAccessGrantedEmail_({
    authorName: props.fw_author || "",
    issueNumber: issueNumber,
    title: props.fw_title || ("Proposal #" + issueNumber),
    issueUrl: "https://github.com/frontierwork/frontierwork/issues/" + issueNumber,
    folderId: folder.id,
    folderName: folder.name,
    grantedEmail: cleanEmail,
    ccEmail: props.fw_reg_email || "",
    track: props.fw_track || "track-b",
    subject: "[FrontierWork #" + issueNumber + "] Private Google Drive Upload Folder Ready",
    isFollowUp: true,
    maintainerContact: cfg.maintainerContact,
    senderName: cfg.senderName,
  });
  updateFolderAppProperties_(folder.id, {
    fw_granted: cleanEmail,
    fw_status: "shared",
  });
  Logger.log("Granted " + cleanEmail + " on " + folder.name);
}
