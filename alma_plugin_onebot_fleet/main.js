/**
 * OneBot Fleet integration plugin for Alma (>=0.4.3129), standard ES Module.
 *
 * Security and delivery invariants:
 * - Connects only to 127.0.0.1 via native fetch + Authorization Bearer header.
 * - Holds only an independent bridge token, never Gateway or OneBot credentials.
 * - Never puts credentials in URLs, request bodies, logs, or error messages.
 * - Preserves real sender, kind, mentioned, stable chatId, account, and opaque anchor.
 * - Distinguishes queued/waiting/ignored/busy/duplicate; queued is handoff only.
 * - Sends only when replyTo, chatId, kind, account, expiry, and handoff all match.
 * - Rejects proactive sends, follow-up chunks without replyTo, and any attachments.
 * - Reports send success only when the bridge returns status="sent" with numeric messageId.
 */

const CHANNEL_ID = "onebot-fleet";
const CHANNEL_NAME = "OneBot Fleet";
const ANCHOR_RE = /^obfa_[a-f0-9]{32}$/;
const ENV_NAME_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;
const TOKEN_RE = /^[!-~]{32,512}$/;
const ACCOUNT_RE = /^[A-Za-z0-9_][A-Za-z0-9_-]{0,127}$/;
const MESSAGE_ID_RE = /^-?[0-9]{1,64}$/;
const HANDOFF_STATUSES = new Set(["queued", "waiting", "ignored", "busy", "duplicate"]);
const ATTACHMENT_KEYS = [
  "attachments",
  "attachment",
  "files",
  "file",
  "media",
  "images",
  "image",
  "audio",
  "video",
  "voice",
  "sticker",
  "segments",
];
const MAX_SEEN_ANCHORS = 4096;
const MAX_STREAM_LINE_BYTES = 65536;
const REQUEST_TIMEOUT_MS = 15000;

function readSetting(context, key, fallback) {
  if (context && context.settings) {
    if (typeof context.settings.get === "function") {
      const value = context.settings.get(key);
      if (value !== undefined) {
        return value;
      }
    } else if (Object.prototype.hasOwnProperty.call(context.settings, key)) {
      const value = context.settings[key];
      if (value !== undefined) {
        return value;
      }
    }
  }
  if (context && context.config && Object.prototype.hasOwnProperty.call(context.config, key)) {
    const value = context.config[key];
    if (value !== undefined) {
      return value;
    }
  }
  return fallback;
}

function resolveEnv(context, name) {
  if (context && context.env && typeof context.env[name] === "string") {
    return context.env[name];
  }
  if (typeof process !== "undefined" && process && process.env && typeof process.env[name] === "string") {
    return process.env[name];
  }
  return undefined;
}

function logSafe(context, level, message) {
  const logger = context && context.logger;
  if (logger && typeof logger[level] === "function") {
    try {
      logger[level](message);
    } catch (_) {
      // Never allow logger errors to break lifecycle cleanup.
    }
  }
}

function hasAttachments(outbound) {
  for (const key of ATTACHMENT_KEYS) {
    if (!Object.prototype.hasOwnProperty.call(outbound, key)) {
      continue;
    }
    const val = outbound[key];
    if (val === undefined || val === null) {
      continue;
    }
    if (Array.isArray(val) && val.length === 0) {
      continue;
    }
    return true;
  }
  return false;
}

function validatePlainText(value) {
  return (
    typeof value === "string" &&
    value.length > 0 &&
    value.length <= 4000 &&
    value.trim().length > 0 &&
    !value.includes("\u0000") &&
    !value.includes("[CQ:")
  );
}

function normalizeReceiveOutcome(result) {
  let raw = null;
  if (typeof result === "string") {
    raw = result;
  } else if (result && typeof result === "object") {
    if (typeof result.status === "string") {
      raw = result.status;
    } else if (typeof result.outcome === "string") {
      raw = result.outcome;
    }
  }
  return raw && HANDOFF_STATUSES.has(raw) ? raw : "unknown";
}

function validateConfig(context) {
  if (readSetting(context, "bridgeToken", undefined) !== undefined) {
    throw new Error("Plaintext bridgeToken setting is forbidden; supply credential via tokenEnv");
  }
  const enabled = readSetting(context, "enabled", false);
  if (enabled !== true) {
    return { enabled: false };
  }
  const hostOverride = readSetting(context, "bridgeHost", "127.0.0.1");
  if (hostOverride !== "127.0.0.1") {
    throw new Error("OneBot Fleet bridge host must be 127.0.0.1");
  }
  const port = readSetting(context, "bridgePort", 18793);
  if (!Number.isInteger(port) || port < 1024 || port > 65535) {
    throw new Error("Invalid OneBot Fleet bridge port");
  }
  const expectedAccount = readSetting(context, "account", "");
  if (expectedAccount !== "" && (typeof expectedAccount !== "string" || !ACCOUNT_RE.test(expectedAccount))) {
    throw new Error("Invalid OneBot Fleet account setting");
  }
  const tokenEnv = readSetting(context, "tokenEnv", "ONEBOT_FLEET_ALMA_BRIDGE_TOKEN");
  if (typeof tokenEnv !== "string" || !ENV_NAME_RE.test(tokenEnv)) {
    throw new Error("Invalid OneBot Fleet bridge tokenEnv setting");
  }
  const token = resolveEnv(context, tokenEnv);
  if (typeof token !== "string" || !TOKEN_RE.test(token)) {
    throw new Error("Missing or invalid OneBot Fleet bridge credential");
  }
  const retryInitialMs = readSetting(context, "retryInitialMs", 500);
  const retryMaxMs = readSetting(context, "retryMaxMs", 30000);
  return {
    enabled: true,
    port,
    baseUrl: `http://127.0.0.1:${port}/v1/alma`,
    token,
    expectedAccount,
    retryInitialMs: Number.isInteger(retryInitialMs) && retryInitialMs >= 20 ? retryInitialMs : 500,
    retryMaxMs: Number.isInteger(retryMaxMs) && retryMaxMs >= 50 ? retryMaxMs : 30000,
  };
}

function validateEventFrame(frame, expectedAccount) {
  if (!frame || typeof frame !== "object" || frame.type !== "message") {
    return null;
  }
  if (
    typeof frame.anchor !== "string" ||
    !ANCHOR_RE.test(frame.anchor) ||
    typeof frame.chatId !== "string" ||
    frame.chatId.length === 0 ||
    (frame.kind !== "private" && frame.kind !== "group") ||
    typeof frame.account !== "string" ||
    !ACCOUNT_RE.test(frame.account) ||
    (expectedAccount && frame.account !== expectedAccount) ||
    typeof frame.sender !== "string" ||
    frame.sender.length === 0 ||
    !validatePlainText(frame.text) ||
    typeof frame.mentioned !== "boolean" ||
    typeof frame.expiresAt !== "number" ||
    !Number.isFinite(frame.expiresAt) ||
    frame.expiresAt <= 0
  ) {
    return null;
  }
  const timestamp =
    typeof frame.timestamp === "number" && Number.isFinite(frame.timestamp)
      ? frame.timestamp
      : Math.floor(Date.now() / 1000);
  return {
    anchor: frame.anchor,
    chatId: frame.chatId,
    kind: frame.kind,
    account: frame.account,
    sender: frame.sender,
    text: frame.text,
    mentioned: frame.mentioned,
    timestamp,
    expiresAt: frame.expiresAt,
  };
}

export async function activate(context) {
  if (!context || !context.channels || typeof context.channels.register !== "function") {
    throw new Error("Alma channels API is unavailable");
  }
  const config = validateConfig(context);
  if (!config.enabled) {
    logSafe(context, "info", "OneBot Fleet channel plugin is disabled by configuration.");
    return {
      dispose() {},
    };
  }

  let disposed = false;
  let bridgeAccount = config.expectedAccount || "";
  let streamController = null;
  let reconnectTimer = null;
  const activeControllers = new Set();
  const anchors = new Map();
  const seenAnchors = new Set();

  function trackAnchor(anchor, record) {
    if (seenAnchors.size >= MAX_SEEN_ANCHORS) {
      const oldest = seenAnchors.values().next().value;
      if (oldest !== undefined) {
        seenAnchors.delete(oldest);
        anchors.delete(oldest);
      }
    }
    seenAnchors.add(anchor);
    anchors.set(anchor, record);
  }

  function pruneExpired() {
    const nowSec = Date.now() / 1000;
    for (const [anchor, record] of anchors.entries()) {
      if (!record.sending && (nowSec >= record.expiresAt + 60 || record.delivery !== "idle")) {
        if (record.delivery !== "idle" && nowSec >= record.expiresAt + 30) {
          anchors.delete(anchor);
        } else if (nowSec >= record.expiresAt + 60) {
          anchors.delete(anchor);
        }
      }
    }
  }

  async function bridgeFetch(path, options = {}) {
    if (disposed) {
      throw new Error("OneBot Fleet plugin is disposed");
    }
    const controller = new AbortController();
    activeControllers.add(controller);
    const timeoutId =
      options.noTimeout === true
        ? null
        : setTimeout(() => controller.abort(new Error("request_timeout")), REQUEST_TIMEOUT_MS);
    if (timeoutId && typeof timeoutId.unref === "function") {
      timeoutId.unref();
    }
    if (options.isStream) {
      streamController = controller;
    }
    const headers = {
      Authorization: `Bearer ${config.token}`,
    };
    let body;
    if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(options.body);
    }
    try {
      const response = await fetch(config.baseUrl + path, {
        method: options.method || "GET",
        headers,
        body,
        redirect: "error",
        signal: controller.signal,
      });
      if (timeoutId) {
        clearTimeout(timeoutId);
      }
      if (!options.isStream) {
        activeControllers.delete(controller);
      }
      return { response, controller };
    } catch (err) {
      if (timeoutId) {
        clearTimeout(timeoutId);
      }
      activeControllers.delete(controller);
      if (streamController === controller) {
        streamController = null;
      }
      throw new Error(disposed ? "channel_disposed" : "bridge_unreachable");
    }
  }

  async function bridgeJson(path, options = {}) {
    const { response } = await bridgeFetch(path, options);
    let data = null;
    try {
      data = await response.json();
    } catch (_) {
      data = null;
    }
    return { status: response.status, ok: response.ok, data };
  }

  async function handleOutboundSend(outbound) {
    if (disposed) {
      throw new Error("channel_disposed");
    }
    if (!outbound || typeof outbound !== "object" || Array.isArray(outbound)) {
      throw new Error("invalid_outbound_message");
    }
    if (hasAttachments(outbound)) {
      throw new Error("attachments_not_supported");
    }
    if (typeof outbound.replyTo !== "string" || outbound.replyTo.trim().length === 0) {
      throw new Error("reply_to_required");
    }
    if (!ANCHOR_RE.test(outbound.replyTo)) {
      throw new Error("unknown_reply_anchor");
    }
    if (!validatePlainText(outbound.text)) {
      throw new Error("invalid_reply_text");
    }
    if (
      typeof outbound.chatId !== "string" ||
      outbound.chatId.length === 0 ||
      (outbound.kind !== "private" && outbound.kind !== "group") ||
      typeof outbound.account !== "string" ||
      !ACCOUNT_RE.test(outbound.account)
    ) {
      throw new Error("invalid_outbound_target");
    }

    const record = anchors.get(outbound.replyTo);
    if (!record) {
      throw new Error("unknown_reply_anchor");
    }
    if (record.handoffPromise) {
      await record.handoffPromise;
    }
    if (disposed) {
      throw new Error("channel_disposed");
    }
    if (
      !record.handoffConfirmed ||
      (record.handoff !== "queued" && record.handoff !== "waiting")
    ) {
      throw new Error("anchor_not_replyable");
    }
    if (
      outbound.chatId !== record.chatId ||
      outbound.kind !== record.kind ||
      outbound.account !== record.account
    ) {
      throw new Error("anchor_target_mismatch");
    }
    if (Date.now() >= record.expiresAt * 1000) {
      record.delivery = "expired";
      throw new Error("anchor_expired");
    }
    if (record.sending || record.delivery !== "idle") {
      throw new Error("anchor_already_used");
    }

    record.sending = true;
    try {
      const { ok, data } = await bridgeJson("/replies", {
        method: "POST",
        body: {
          anchor: outbound.replyTo,
          chatId: outbound.chatId,
          kind: outbound.kind,
          account: outbound.account,
          text: outbound.text,
        },
      });
      if (
        ok &&
        data &&
        typeof data === "object" &&
        data.anchor === outbound.replyTo &&
        data.status === "sent" &&
        typeof data.messageId === "string" &&
        MESSAGE_ID_RE.test(data.messageId)
      ) {
        record.delivery = "sent";
        record.messageId = data.messageId;
        return {
          status: "sent",
          messageId: data.messageId,
        };
      }
      if (data && typeof data === "object" && data.status === "failed") {
        record.delivery = "failed";
        throw new Error("delivery_failed");
      }
      record.delivery = "uncertain";
      throw new Error("delivery_unconfirmed");
    } catch (err) {
      if (record.delivery === "idle") {
        record.delivery = "uncertain";
      }
      if (err instanceof Error) {
        throw err;
      }
      throw new Error("delivery_unconfirmed");
    } finally {
      record.sending = false;
    }
  }

  const registration = await context.channels.register({
    id: CHANNEL_ID,
    name: CHANNEL_NAME,
    description: "Conservative plain-text OneBot Fleet channel via local loopback bridge",
    send: handleOutboundSend,
  });

  async function invokeReceive(inbound) {
    if (registration && typeof registration.receive === "function") {
      return await registration.receive(inbound);
    }
    if (typeof context.channels.receive === "function") {
      return context.channels.receive.length >= 2
        ? await context.channels.receive(CHANNEL_ID, inbound)
        : await context.channels.receive(inbound);
    }
    throw new Error("channels_receive_unavailable");
  }

  async function handleIncomingEvent(rawFrame) {
    pruneExpired();
    const event = validateEventFrame(rawFrame, bridgeAccount || config.expectedAccount);
    if (!event) {
      return;
    }
    if (seenAnchors.has(event.anchor)) {
      // Duplicate event delivery must not re-trigger Alma receive().
      return;
    }
    const record = {
      anchor: event.anchor,
      chatId: event.chatId,
      kind: event.kind,
      account: event.account,
      sender: event.sender,
      expiresAt: event.expiresAt,
      handoff: "receiving",
      handoffConfirmed: false,
      handoffPromise: null,
      sending: false,
      delivery: "idle",
      messageId: null,
    };
    trackAnchor(event.anchor, record);

    const inbound = {
      id: event.anchor,
      chatId: event.chatId,
      kind: event.kind,
      account: event.account,
      sender: {
        id: event.sender,
        name: event.sender,
      },
      text: event.text,
      mentioned: event.mentioned,
      timestamp: event.timestamp,
    };

    let outcome = "unknown";
    try {
      const result = await invokeReceive(inbound);
      outcome = normalizeReceiveOutcome(result);
    } catch (_) {
      outcome = "unknown";
    }
    if (disposed) {
      record.handoff = "uncertain";
      record.handoffConfirmed = false;
      return;
    }

    // Note: "queued" means Alma accepted the handoff only; it is never delivery confirmation.
    record.handoff = outcome;
    const ackPromise = (async () => {
      try {
        const { ok } = await bridgeJson("/handoffs", {
          method: "POST",
          body: { anchor: event.anchor, status: outcome },
        });
        if (ok && (outcome === "queued" || outcome === "waiting")) {
          record.handoffConfirmed = true;
        } else {
          record.handoffConfirmed = false;
          if (!ok) {
            record.handoff = "uncertain";
          }
        }
      } catch (_) {
        record.handoff = "uncertain";
        record.handoffConfirmed = false;
      } finally {
        record.handoffPromise = null;
      }
    })();
    record.handoffPromise = ackPromise;
    await ackPromise;
  }

  async function verifyCapabilities() {
    const { ok, status, data } = await bridgeJson("/capabilities");
    if (status === 401 || status === 403) {
      const err = new Error("bridge_auth_rejected");
      err.fatal = true;
      throw err;
    }
    if (
      !ok ||
      !data ||
      data.version !== 1 ||
      data.channel !== CHANNEL_ID ||
      data.format !== "text" ||
      data.attachments !== false ||
      data.proactive !== false ||
      typeof data.account !== "string" ||
      !ACCOUNT_RE.test(data.account)
    ) {
      throw new Error("bridge_capabilities_invalid");
    }
    if (config.expectedAccount && data.account !== config.expectedAccount) {
      const err = new Error("bridge_account_mismatch");
      err.fatal = true;
      throw err;
    }
    bridgeAccount = data.account;
  }

  async function consumeStream() {
    const { response, controller } = await bridgeFetch("/events", {
      method: "GET",
      isStream: true,
      noTimeout: true,
    });
    try {
      if (response.status === 401 || response.status === 403) {
        const err = new Error("bridge_auth_rejected");
        err.fatal = true;
        throw err;
      }
      if (!response.ok || !response.body) {
        throw new Error("bridge_stream_rejected");
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";
      while (!disposed) {
        const { done, value } = await reader.read();
        if (done) {
          break;
        }
        buffer += decoder.decode(value, { stream: true });
        if (buffer.length > MAX_STREAM_LINE_BYTES * 2) {
          throw new Error("bridge_stream_overflow");
        }
        let newlineIndex;
        while ((newlineIndex = buffer.indexOf("\n")) !== -1) {
          const line = buffer.slice(0, newlineIndex).trim();
          buffer = buffer.slice(newlineIndex + 1);
          if (!line) {
            continue;
          }
          let parsed;
          try {
            parsed = JSON.parse(line);
          } catch (_) {
            continue;
          }
          if (!parsed || typeof parsed !== "object") {
            continue;
          }
          if (parsed.type === "ping" || parsed.type === "ready") {
            continue;
          }
          if (parsed.type === "message") {
            await handleIncomingEvent(parsed);
          }
        }
      }
      try {
        await reader.cancel();
      } catch (_) {
        // Ignore stream cancellation error during shutdown.
      }
    } finally {
      activeControllers.delete(controller);
      if (streamController === controller) {
        streamController = null;
      }
    }
  }

  let delayMs = config.retryInitialMs;
  const loopPromise = (async () => {
    while (!disposed) {
      try {
        await verifyCapabilities();
        delayMs = config.retryInitialMs;
        await consumeStream();
      } catch (err) {
        if (disposed) {
          break;
        }
        if (err && err.fatal) {
          logSafe(context, "error", "OneBot Fleet bridge rejected credentials or policy; stopping reconnect.");
          break;
        }
        logSafe(context, "warn", "OneBot Fleet bridge stream disconnected; scheduling reconnect.");
      }
      if (disposed) {
        break;
      }
      await new Promise((resolve) => {
        reconnectTimer = setTimeout(() => {
          reconnectTimer = null;
          resolve();
        }, delayMs);
        if (typeof reconnectTimer.unref === "function") {
          reconnectTimer.unref();
        }
      });
      delayMs = Math.min(config.retryMaxMs, delayMs * 2);
    }
  })();
  loopPromise.catch(() => {});

  return {
    dispose() {
      if (disposed) {
        return;
      }
      disposed = true;
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      if (streamController) {
        try {
          streamController.abort(new Error("channel_disposed"));
        } catch (_) {}
        streamController = null;
      }
      for (const controller of activeControllers) {
        try {
          controller.abort(new Error("channel_disposed"));
        } catch (_) {}
      }
      activeControllers.clear();
      anchors.clear();
      if (registration && typeof registration.dispose === "function") {
        try {
          registration.dispose();
        } catch (_) {}
      }
    },
  };
}

export default { activate };
