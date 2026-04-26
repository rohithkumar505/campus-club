"""
Production-style safety: secret key, logging, error handlers, security headers.
Stops the server from returning raw tracebacks in production; logs errors instead.
"""
from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import sys
import traceback
from logging.handlers import RotatingFileHandler
from typing import Any

from flask import Response, g, jsonify, redirect, render_template, request, flash
from werkzeug.exceptions import HTTPException

_DEFAULT_DEV_KEY = "dev_campus_insecure_please_set_CAMPUS_SECRET_key!"


def _is_vercel_runtime() -> bool:
    return (os.environ.get("VERCEL") or "").lower() in ("1", "true", "yes")


def _vercel_secret_fallback() -> str:
    """Stable 64-char hex for sessions when production is on but CAMPUS_SECRET_KEY is missing on Vercel."""
    h = hashlib.sha256(
        "|:|".join(
            [
                os.environ.get("VERCEL_GIT_COMMIT_SHA", "") or "no-sha",
                os.environ.get("VERCEL_URL", "") or os.environ.get("VERCEL_BRANCH_URL", "") or "no-url",
                os.environ.get("VERCEL_DEPLOYMENT_ID", "") or "no-deploy",
                "campus_club_secret_salt_v1",
            ]
        ).encode("utf-8", errors="replace")
    )
    return h.hexdigest()  # 64 chars, stable per deploy


def is_production() -> bool:
    e = (os.environ.get("FLASK_ENV") or os.environ.get("CAMPUS_ENV") or "").strip().lower()
    if e in ("production", "prod", "1", "true", "yes"):
        return True
    return (os.environ.get("CAMPUS_PRODUCTION", "").strip() or "").lower() in ("1", "true", "yes")


def _resolve_secret_key() -> str:
    key = (
        os.environ.get("CAMPUS_SECRET_KEY")
        or os.environ.get("CAMPUS_FLASK_SECRET")
        or os.environ.get("SECRET_KEY")
        or ""
    ).strip()
    if is_production():
        if len(key) >= 32:
            return key
        if _is_vercel_runtime():
            # Production flags without a long user key crash import on Vercel (FUNCTION_INVOCATION_FAILED).
            # Use a deploy-stable derived key; set CAMPUS_SECRET_KEY in the dashboard to control rotation.
            return _vercel_secret_fallback()
        raise RuntimeError(
            "CAMPUS_SECRET_KEY (or SECRET_KEY) must be at least 32 random characters in production. "
            'e.g. python -c "import secrets; print(secrets.token_hex(32))"'
        )
    if key and len(key) >= 8:
        return key
    return _DEFAULT_DEV_KEY if len(key) < 8 else key


def configure_app(app) -> None:
    pro = is_production()
    raw = (
        os.environ.get("CAMPUS_SECRET_KEY")
        or os.environ.get("CAMPUS_FLASK_SECRET")
        or os.environ.get("SECRET_KEY")
        or ""
    ).strip()
    app.config["SECRET_KEY"] = _resolve_secret_key()
    if pro and _is_vercel_runtime() and len(raw) < 32:
        app.logger.warning(
            "CAMPUS_SECRET_KEY not set (or < 32 chars) while in production mode — using a Vercel-derived key. "
            "Set a long CAMPUS_SECRET_KEY in the Vercel project env for full control and safer rotation."
        )
    app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024

    want_secure = (os.environ.get("CAMPUS_SESSION_SECURE", "").strip() or "").lower() in (
        "1",
        "true",
        "yes",
    ) or pro
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = want_secure
    if pro:
        app.config["PREFERRED_URL_SCHEME"] = (os.environ.get("CAMPUS_PREFERRED_URL_SCHEME", "https") or "https").lower()

    app.logger.setLevel(logging.DEBUG if (not pro and app.debug) else logging.INFO)
    if not any(
        type(h) is logging.StreamHandler and getattr(h, "stream", None) in (sys.stderr, sys.stdout)
        for h in app.logger.handlers
    ):
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        app.logger.addHandler(sh)

    logpath = (os.environ.get("CAMPUS_LOG_FILE", "") or "").strip()
    if logpath:
        try:
            fh = RotatingFileHandler(
                logpath, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
            )
            fh.setFormatter(
                logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
            )
            app.logger.addHandler(fh)
        except OSError as e:
            app.logger.error("CAMPUS_LOG_FILE not usable: %s", e)

    if not pro and (str(app.config.get("SECRET_KEY") or "")).startswith("dev_"):
        app.logger.warning(
            "Using default dev SECRET_KEY; set CAMPUS_SECRET_KEY for any shared deploy."
        )


def register_error_handlers(app) -> None:
    pro = is_production()

    @app.errorhandler(HTTPException)
    def _handle_http(e: HTTPException):
        path = request.path or ""
        is_api = path.startswith("/api/")

        if is_api:
            return (
                jsonify(
                    ok=False,
                    error=((e.description or e.name or "Error")[:500]),
                    code=e.code,
                ),
                e.code,
            )
        if e.code == 404:
            return render_template("errors/404.html", title="Not found"), 404
        if e.code == 413:
            flash("Upload or request body too large. Maximum is 2MB (event posters, etc.).", "error")
            r = (request.referrer or "").strip()
            ur = request.url_root
            if r and ur and r.startswith(ur):
                return redirect(r)
            return render_template("errors/413.html", title="File too large"), 413
        return e.get_response()

    @app.errorhandler(Exception)
    def _handle_unexpected(e: Exception) -> Any:
        if isinstance(e, HTTPException):
            return e.get_response()
        is_sql = isinstance(
            e,
            (sqlite3.Error, sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError),
        )
        app.logger.exception("Unhandled: %s", e)
        is_api = (request.path or "").startswith("/api/") or request.is_json
        if is_api:
            msg = (
                "A database error occurred. Please try again."
                if is_sql
                else "A server error occurred. Please try again later."
            )
            out: dict = {"ok": False, "error": msg}
            if (not pro) and app.debug and (not is_sql):
                out["type"] = type(e).__name__
            return jsonify(out), 500
        if pro or not app.debug:
            return render_template("errors/500.html", title="Server error"), 500
        return (
            render_template("errors/500_debug.html", title="Server error (debug)", tb=traceback.format_exc()),
            500,
        )


def register_request_hooks(app) -> None:
    @app.after_request
    def _security_headers(resp: Response) -> Response:
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=()")
        if is_production():
            resp.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        return resp

    @app.before_request
    def _g_path() -> None:
        g.campus_path = request.path or ""


def apply_hardening(app) -> None:
    configure_app(app)
    register_error_handlers(app)
    register_request_hooks(app)
