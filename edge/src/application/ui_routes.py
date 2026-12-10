"""Serve le interfacce della cartella ui/ (display giocatori e dashboard GM).

Sono pagine statiche: il display riceve lo stato dal broker (MQTT su WebSocket,
porta 9001), la dashboard usa le API /api/game con il token del game master.
"""
import os

from flask import Blueprint, redirect, request, send_from_directory

UI_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "ui"))

ui = Blueprint("ui", __name__)


@ui.route("/")
def home():
    return send_from_directory(UI_DIR, "index.html")


@ui.route("/player")
def player():
    return redirect("/player/")


@ui.route("/gm")
def gm():
    return redirect("/gm/")


@ui.route("/player/")
@ui.route("/gm/")
def page_index():
    return send_from_directory(os.path.join(UI_DIR, request.path.strip("/")), "index.html")


@ui.route("/<any(player, gm, shared):area>/<path:filename>")
def assets(area, filename):
    return send_from_directory(os.path.join(UI_DIR, area), filename)
