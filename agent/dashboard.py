from __future__ import annotations

import json
import re
import secrets
import socket
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .storage import Storage
from . import __version__
from .typography import with_fonts

STATIC_DIR = Path(__file__).resolve().parent / "static"
HERO_IMAGE = STATIC_DIR / "nexus-mountain.jpg"
FONT_DIR = STATIC_DIR / "fonts"
FONT_ASSETS = {
    "/assets/fonts/fio.woff2": (FONT_DIR / "fio.woff2", "font/woff2"),
    "/assets/fonts/ga-arco-bold.woff2": (FONT_DIR / "ga-arco-bold.woff2", "font/woff2"),
    "/assets/fonts/ga-arco-medium.woff2": (FONT_DIR / "ga-arco-medium.woff2", "font/woff2"),
    "/assets/fonts/ibm-plex-sans-latin.woff2": (FONT_DIR / "ibm-plex-sans-latin.woff2", "font/woff2"),
    "/assets/fonts/ibm-plex-mono-500-latin.woff2": (FONT_DIR / "ibm-plex-mono-500-latin.woff2", "font/woff2"),
}

#: Limites de tamanho das rotas de leitura de conversa (ver `_conversations_get`).
LIST_GOAL_CHARS = 300
PROMPT_PREVIEW_CHARS = 1000
DETAIL_TEXT_CHARS = 8000

HTML = r"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#080711"><title>NEXUS — AI Workspace</title>
<style>
:root{color-scheme:dark;--bg:#080711;--panel:#100e1d;--line:rgba(185,153,255,.15);--line2:rgba(185,153,255,.28);--text:#f1edff;--muted:#a19ab8;--dim:#6e6687;--violet:#ae7cff;--green:#8de0bc;--amber:#e5c184;--red:#ed8d9a}
*{box-sizing:border-box}html,body{margin:0;min-height:100%;background:radial-gradient(ellipse at 74% 6%,rgba(94,47,158,.17),transparent 38%),var(--bg);color:var(--text);font:14px/1.5 Inter,"Segoe UI",system-ui,sans-serif}
button,input,select,textarea{font:inherit}button{cursor:pointer}.app{min-height:100vh;display:grid;grid-template-columns:236px minmax(0,1fr)}
.sidebar{position:sticky;top:0;height:100vh;border-right:1px solid var(--line);padding:24px 16px 18px;background:rgba(10,8,19,.88);backdrop-filter:blur(22px);display:flex;flex-direction:column;z-index:5}
.brand{display:flex;align-items:center;gap:12px;padding:6px 10px 28px}.brand-mark{width:37px;height:37px;border-radius:12px;display:grid;place-items:center;background:linear-gradient(145deg,#b58cff,#7143bd);box-shadow:0 0 28px rgba(167,118,255,.34);font-size:19px;font-weight:800;color:white}.brand strong{display:block;font-size:17px;letter-spacing:.19em;font-weight:720}.brand small{display:block;color:var(--dim);font-size:9px;letter-spacing:.22em;margin-top:1px}
.nav-label{color:#6d6682;font-size:9px;font-weight:700;letter-spacing:.2em;padding:10px 12px}.nav{display:grid;gap:5px}.nav button{width:100%;text-align:left;border:1px solid transparent;background:transparent;color:var(--muted);padding:11px 12px;border-radius:10px;display:flex;align-items:center;gap:12px;transition:.18s}.nav button:hover{background:rgba(174,124,255,.07);color:var(--text)}.nav button.active{background:linear-gradient(90deg,rgba(154,100,237,.19),rgba(154,100,237,.04));border-color:rgba(174,124,255,.23);color:#e8d9ff;box-shadow:inset 2px 0 #b78bff}.nav .ico{width:18px;text-align:center;color:#a98bdf;font-size:17px}
.sidebar-bottom{margin-top:auto}.local-pill{display:flex;align-items:center;gap:9px;border:1px solid var(--line);border-radius:11px;padding:12px;color:var(--muted);font-size:11px;background:rgba(255,255,255,.018)}.dot{width:7px;height:7px;border-radius:50%;background:var(--green);box-shadow:0 0 12px rgba(141,224,188,.75);flex:none}.sidebar-note{font-size:10px;line-height:1.5;color:#635b78;margin:12px 8px 2px}
.main{min-width:0;padding:23px 30px 48px;max-width:1720px;width:100%;margin:0 auto}.topbar{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:22px}.breadcrumb{font-size:11px;color:var(--dim);letter-spacing:.1em;text-transform:uppercase}.breadcrumb b{color:#c8b2ef;font-weight:600}.top-actions{display:flex;align-items:center;gap:10px}.icon-btn{border:1px solid var(--line);background:rgba(255,255,255,.025);border-radius:10px;color:var(--muted);padding:8px 11px}.icon-btn:hover{border-color:var(--line2);color:var(--text)}.avatar{width:31px;height:31px;border-radius:50%;display:grid;place-items:center;background:linear-gradient(145deg,#4b3677,#211938);border:1px solid rgba(190,156,255,.3);color:#e7d9ff;font-size:11px}
.hero{min-height:252px;position:relative;overflow:hidden;border-radius:18px;border:1px solid var(--line2);background:#0d0a19 url('/assets/nexus-mountain.jpg') center 47%/cover no-repeat;box-shadow:0 18px 60px rgba(0,0,0,.32);margin-bottom:18px}.hero:before{content:"";position:absolute;inset:0;background:linear-gradient(90deg,rgba(9,7,18,.98) 0%,rgba(12,8,23,.83) 44%,rgba(11,8,22,.28) 100%),linear-gradient(0deg,rgba(9,7,18,.68),transparent 50%)}.hero-content{position:relative;z-index:1;padding:31px 34px;max-width:690px}.eyebrow{font-size:9px;letter-spacing:.24em;text-transform:uppercase;color:#c3a0ff;font-weight:700}.hero h1{font-size:clamp(26px,3.1vw,40px);line-height:1.09;letter-spacing:-.035em;margin:12px 0;font-weight:650}.hero h1 span{background:linear-gradient(95deg,#e4ceff,#a578f2 56%,#8edfe5);-webkit-background-clip:text;background-clip:text;color:transparent}.hero p{margin:0;color:#b8aecb;max-width:520px;font-size:13px;line-height:1.7}.hero-meta{display:flex;gap:9px;flex-wrap:wrap;margin-top:21px}.tag{border:1px solid rgba(201,173,255,.21);background:rgba(21,14,37,.56);border-radius:999px;padding:5px 10px;font-size:10px;color:#c9b9e3}
.section-head{display:flex;align-items:end;justify-content:space-between;gap:14px;margin:22px 0 12px}.section-head h2{font-size:14px;margin:0;font-weight:650}.section-head p{font-size:11px;color:var(--dim);margin:3px 0 0}
.layout{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(270px,.82fr);gap:16px;align-items:start}.card{border:1px solid var(--line);background:linear-gradient(145deg,rgba(22,17,38,.95),rgba(13,11,23,.96));border-radius:15px;padding:18px;box-shadow:0 10px 34px rgba(0,0,0,.14);min-width:0}.card-title{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:15px}.card-title h3{margin:0;font-size:13px;font-weight:630}.card-title small{font-size:10px;color:var(--dim)}
.field{display:grid;gap:6px;margin-bottom:12px}.field label{color:#a79bbd;font-size:10px;letter-spacing:.08em;text-transform:uppercase}.field input,.field select,.field textarea,.search-input{width:100%;border-radius:9px;border:1px solid rgba(181,153,229,.18);background:rgba(5,4,12,.55);color:var(--text);padding:11px 12px;outline:none}.field textarea{min-height:96px;resize:vertical;line-height:1.5}.field input:focus,.field select:focus,.field textarea:focus,.search-input:focus{border-color:rgba(174,124,255,.7);box-shadow:0 0 0 3px rgba(147,94,220,.12)}.form-grid{display:grid;grid-template-columns:1fr 150px;gap:12px}
.actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:2px}.primary{border:1px solid rgba(205,177,255,.38);border-radius:9px;background:linear-gradient(110deg,#8655cd,#6840ae);color:white;font-weight:650;padding:10px 16px;box-shadow:0 5px 20px rgba(116,70,182,.22)}.primary:hover{filter:brightness(1.12)}.primary:disabled{opacity:.55;cursor:wait}.secondary{border:1px solid var(--line2);border-radius:9px;background:rgba(255,255,255,.025);color:#c9b6e8;padding:10px 14px}.note{font-size:10px;color:var(--dim);line-height:1.55;margin-top:10px}
.stat-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.stat{border:1px solid rgba(185,153,255,.12);border-radius:11px;padding:13px;background:rgba(255,255,255,.018);min-height:77px}.stat b{display:block;font-size:23px;line-height:1.2;letter-spacing:-.03em;font-weight:650}.stat span{display:block;color:var(--dim);font-size:10px;margin-top:5px}.status-list{display:grid;gap:11px}.status-row{display:flex;justify-content:space-between;align-items:center;gap:10px;font-size:11px;color:var(--muted)}.status-row strong{font-size:10px;font-weight:600;color:#d9c8f5}.status-label{display:inline-flex;align-items:center;gap:7px}.status-label .dot{width:6px;height:6px}
.divider{height:1px;background:var(--line);margin:14px 0}.pill{display:inline-flex;align-items:center;gap:5px;padding:4px 8px;border-radius:999px;font-size:9px;letter-spacing:.04em;border:1px solid var(--line)}.pill.good{color:var(--green);border-color:rgba(141,224,188,.24);background:rgba(75,172,125,.06)}.pill.warn{color:var(--amber);border-color:rgba(229,193,132,.24);background:rgba(229,193,132,.05)}.pill.off{color:#aaa1ba;background:rgba(255,255,255,.025)}
.result{margin-top:15px}.result-top{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px}.result-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:9px}.result-item{border:1px solid var(--line);border-radius:10px;padding:12px;background:rgba(255,255,255,.018);min-width:0}.result-item small{display:block;color:var(--dim);font-size:9px;text-transform:uppercase;letter-spacing:.1em}.result-item strong{display:block;margin-top:5px;font-size:12px;overflow-wrap:anywhere}.result-block{border:1px solid var(--line);border-radius:10px;padding:12px;margin-top:9px;background:rgba(255,255,255,.012)}.result-block h4{margin:0 0 8px;color:#d8c4f4;font-size:11px}.result-block p,.result-block li{margin:0;color:var(--muted);font-size:11px;line-height:1.6}.result-block ul{padding-left:18px;margin:0;display:grid;gap:5px}
.entity-list{display:grid;gap:8px}.entity{border:1px solid var(--line);border-radius:10px;padding:12px;background:rgba(255,255,255,.015)}.entity strong{display:block;font-size:12px}.entity small{display:block;font-size:10px;color:var(--dim);margin-top:3px}.entity p{font-size:11px;color:var(--muted);margin:8px 0 0;white-space:pre-wrap;overflow-wrap:anywhere}.project-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:12px}.project-card{border:1px solid var(--line);border-radius:12px;padding:15px;background:linear-gradient(140deg,rgba(27,19,46,.72),rgba(13,11,23,.95))}.project-card h3{font-size:13px;margin:0 0 6px}.project-card p{font-size:10px;color:var(--dim);margin:0 0 12px}.project-card button{border:1px solid var(--line2);background:rgba(173,123,255,.08);border-radius:8px;padding:7px 10px;color:#d9c6f8;font-size:10px}
.search-bar{display:flex;gap:8px;margin-bottom:14px}.search-bar .search-input{flex:1}.table{width:100%;border-collapse:collapse;font-size:11px}.table th,.table td{text-align:left;padding:9px 8px;border-bottom:1px solid var(--line);vertical-align:top}.table th{color:var(--dim);font-size:9px;text-transform:uppercase;letter-spacing:.1em;font-weight:600}.empty{padding:22px;border:1px dashed rgba(185,153,255,.2);border-radius:12px;color:var(--dim);font-size:11px;text-align:center}.prompt-preview{max-height:360px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;background:#090811;border:1px solid var(--line);border-radius:8px;padding:14px;color:#d7cde7;font:12px/1.65 "IBM Plex Mono",monospace}.review-check{display:flex;align-items:center;gap:9px;margin-top:14px;color:#e2d5f4;font-size:12px}.review-check input{accent-color:#a77ce7;width:16px;height:16px}.prepared-review summary{cursor:pointer;color:#d5baff;font-size:11px;margin:10px 0}.warning-box{border:1px solid rgba(229,193,132,.22);border-radius:10px;background:rgba(229,193,132,.045);padding:12px;color:#d5c29e;font-size:11px;line-height:1.6}.error-box{border:1px solid rgba(237,141,154,.22);border-radius:10px;background:rgba(237,141,154,.05);padding:12px;color:#e9a5b0;font-size:11px;line-height:1.6}.hidden{display:none!important}.view-title{margin:4px 0 18px}.view-title h1{font-size:24px;letter-spacing:-.03em;margin:0}.view-title p{color:var(--dim);font-size:11px;margin:5px 0 0}
@media(max-width:1080px){.app{grid-template-columns:205px minmax(0,1fr)}.main{padding:20px}.layout{grid-template-columns:minmax(0,1.3fr) minmax(245px,.8fr)}}
@media(max-width:820px){.app{display:block}.sidebar{position:fixed;left:0;right:0;bottom:0;top:auto;width:100%;height:65px;padding:6px 9px;border-right:0;border-top:1px solid var(--line);display:block;background:rgba(10,8,19,.96)}.brand,.nav-label,.sidebar-bottom{display:none}.nav{display:flex;justify-content:space-around;gap:2px}.nav button{width:auto;min-width:0;padding:7px 9px;display:grid;justify-items:center;gap:1px;font-size:9px}.nav .ico{font-size:16px}.main{padding:16px 14px 86px}.topbar{margin-bottom:15px}.hero{min-height:220px}.hero-content{padding:24px 21px}.layout{grid-template-columns:1fr}.form-grid{grid-template-columns:1fr 120px}.result-grid{grid-template-columns:1fr 1fr}}
@media(max-width:440px){.form-grid{grid-template-columns:1fr}.hero h1{font-size:27px}.hero p{font-size:11px}.top-actions .icon-btn{padding:7px 9px}.stat-grid{grid-template-columns:repeat(2,1fr)}}

/*__NEXUS_FONT_FACES__*/
/* NEXUS desktop system — editorial hierarchy, deliberate spacing, no clipped panels. */
:root{--bg:#090811;--panel:#100e1a;--panel-raised:#151121;--line:rgba(194,169,244,.18);--line2:rgba(194,169,244,.32);--text:#f5f1ff;--muted:#c0b8d0;--dim:#9188a5;--violet:#b58af5;--green:#8fe0ba;--amber:#efc781;--red:#ef99a6}
html,body{min-height:100%;font-family:"IBM Plex Sans","Segoe UI",sans-serif;font-size:15px;line-height:1.6;overflow-x:clip}
body{background:radial-gradient(ellipse at 75% 0%,rgba(116,71,181,.12),transparent 34%),var(--bg)}
.app{min-height:100vh;min-height:100dvh;grid-template-columns:250px minmax(0,1fr);align-items:stretch}
.sidebar{position:sticky;top:0;height:100vh;height:100dvh;min-height:100dvh;overflow-y:auto;overflow-x:hidden;padding:30px 18px 22px;background:#0b0913;border-right:1px solid rgba(194,169,244,.16);backdrop-filter:none}
.brand{padding:4px 12px 42px;gap:0}
.brand-mark{display:none}
.brand strong{font-family:"GA Arco",sans-serif;font-size:30px;line-height:1.05;letter-spacing:-.035em;font-weight:700;color:#f6f1ff}
.brand small{font-family:"IBM Plex Mono",monospace;font-size:10px;letter-spacing:.13em;color:#9a8dab;margin-top:7px}
.nav-label{font-family:"IBM Plex Mono",monospace;font-size:10px;letter-spacing:.14em;color:#81758f;padding:12px 13px}
.nav{gap:6px}
.nav button{font-size:14px;font-weight:500;color:#c0b8d0;padding:12px 13px;min-height:46px;border-radius:8px;gap:13px}
.nav button.active{background:#211832;border-color:rgba(181,138,245,.23);color:#fff;box-shadow:inset 3px 0 #b58af5}
.nav .ico{width:19px;font-size:18px}
.local-pill{font-size:12px;padding:12px;border-radius:8px;background:#12101a}
.sidebar-note{font-size:11px;color:#8d849d;line-height:1.6;margin:12px 8px 2px}
.main{width:100%;max-width:none;min-width:0;min-height:100vh;min-height:100dvh;margin:0;padding:25px clamp(26px,3.2vw,54px) 64px;overflow:visible}
.topbar{min-height:38px;margin-bottom:22px}
.breadcrumb{font-family:"IBM Plex Mono",monospace;font-size:11px;letter-spacing:.08em;color:#8d849d}
.breadcrumb b{color:#d5c3f4;font-weight:500}
.icon-btn{font-size:13px;padding:9px 13px;border-radius:8px;color:#d1c8df}
.avatar{width:34px;height:34px;font-size:12px}
.hero{min-height:276px;margin-bottom:23px;border-radius:13px;border:1px solid rgba(192,166,241,.26);background-color:#0e0a18;background-position:center 48%;box-shadow:0 16px 44px rgba(0,0,0,.22)}
.hero:before{background:linear-gradient(90deg,rgba(8,7,15,.97) 0%,rgba(10,8,19,.88) 44%,rgba(10,8,19,.24) 100%),linear-gradient(0deg,rgba(8,7,15,.54),transparent 55%)}
.hero-content{padding:32px clamp(28px,3.2vw,48px);max-width:1120px}
.eyebrow{font-family:"IBM Plex Mono",monospace;font-size:11px;letter-spacing:.16em;color:#d0b1ff}
.hero h1{font-family:"GA Arco",sans-serif;font-weight:500;font-size:clamp(46px,3.6vw,52px);line-height:1.08;letter-spacing:-.025em;margin:12px 0 11px}
.hero p{font-size:15px;line-height:1.58;color:#d0c8dc;max-width:640px}
.hero-meta{gap:9px;margin-top:22px}
.tag{font-family:"IBM Plex Mono",monospace;font-size:10px;letter-spacing:.055em;padding:6px 10px;border-radius:5px;background:rgba(15,11,25,.72);color:#e2d5f4}
.layout{grid-template-columns:minmax(0,1.55fr) minmax(300px,.82fr);gap:22px;align-items:start}
.layout>div{min-width:0}
.card{padding:25px;background:#100e1a;border:1px solid rgba(194,169,244,.18);border-radius:11px;box-shadow:0 12px 34px rgba(0,0,0,.14)}
.card-title{margin-bottom:20px;align-items:center}
.card-title h3{font-family:"GA Arco",sans-serif;font-size:31px;line-height:1.12;font-weight:500;letter-spacing:-.02em;color:#f5f0ff}
.card-title small{font-family:"IBM Plex Mono",monospace;font-size:11px;color:#9e93b0}
.pill{font-family:"IBM Plex Mono",monospace;font-size:10px;letter-spacing:.035em;padding:5px 9px;border-radius:5px}
.field{gap:8px;margin-bottom:16px}
.field label{font-family:"IBM Plex Mono",monospace;font-size:11px;letter-spacing:.075em;color:#bdb2ce}
.field input,.field select,.field textarea,.search-input{font-family:"IBM Plex Sans",sans-serif;font-size:15px;line-height:1.5;padding:13px 14px;border-radius:7px;border:1px solid rgba(194,169,244,.24);background:#0b0912;color:#f5f1ff}
.field select,.field input{min-height:47px}
.field textarea{min-height:132px;resize:vertical}
.field input::placeholder,.field textarea::placeholder,.search-input::placeholder{color:#81778f}
.field input:focus,.field select:focus,.field textarea:focus,.search-input:focus{border-color:rgba(181,138,245,.8);box-shadow:0 0 0 3px rgba(147,94,220,.13)}
.form-grid{grid-template-columns:minmax(0,1fr) 180px;gap:16px}
.actions{gap:11px;margin-top:5px}
.primary{font-size:14px;font-weight:600;padding:13px 19px;border-radius:7px;background:#8c5bd0;border:1px solid #a879e8;box-shadow:none}
.primary:hover{filter:brightness(1.09)}
.primary:disabled{opacity:.5}
.secondary{font-size:13px;padding:12px 16px;border-radius:7px;border-color:rgba(194,169,244,.28);color:#e1d5f2}
.note{font-size:12px;color:#988ea6;line-height:1.6;margin-top:13px}
.section-head{margin:25px 0 14px}
.section-head h2{font-family:"GA Arco",sans-serif;font-size:31px;line-height:1.12;font-weight:500;letter-spacing:-.02em}
.section-head p{font-size:13px;color:#a29aae;margin-top:5px}
.stat-grid{grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
.stat{min-height:90px;padding:15px 16px;border:1px solid rgba(194,169,244,.17);border-radius:9px;background:#100e1a}
.stat b{font-family:"GA Arco",sans-serif;font-size:32px;font-weight:500;line-height:1.1}
.stat span{font-size:12px;color:#a69cb3;margin-top:7px}
.status-list{gap:14px}
.status-row{font-size:13px;line-height:1.5;color:#c3bbd0;gap:12px}
.status-row strong{font-size:12px;font-weight:600;color:#e2d6f3;text-align:right}
.status-label{gap:9px}
.status-label .dot{width:7px;height:7px}
.divider{margin:20px 0;background:rgba(194,169,244,.15)}
.result{margin-top:20px}
.result-top h3{font-family:"GA Arco",sans-serif;font-size:30px;font-weight:500}
.result-grid{gap:10px}
.result-item{padding:14px;border-radius:8px}
.result-item small{font-family:"IBM Plex Mono",monospace;font-size:10px}
.result-item strong{font-size:14px}
.result-block{padding:15px;margin-top:10px;border-radius:8px}
.result-block h4{font-size:14px;color:#e5d5fb}
.result-block p,.result-block li{font-size:13px;line-height:1.7}
.entity{padding:15px;border-radius:8px}
.entity strong{font-size:14px}
.entity small{font-size:11px}
.entity p{font-size:13px;line-height:1.65}
.project-grid{grid-template-columns:repeat(auto-fill,minmax(270px,1fr));gap:15px}
.project-card{padding:19px;border-radius:9px;background:#11101a;border:1px solid rgba(194,169,244,.18)}
.project-card h3{font-family:"GA Arco",sans-serif;font-size:30px;line-height:1.18;font-weight:500}
.project-card p{font-size:13px;line-height:1.6;color:#a9a0b6}
.project-card button{font-family:"IBM Plex Sans",sans-serif;font-size:12px;padding:9px 12px;border-radius:6px}
.table{font-size:13px}
.table th{font-family:"IBM Plex Mono",monospace;font-size:10px}
.table th,.table td{padding:12px 10px}
.empty{font-size:13px;padding:26px}
.warning-box,.error-box{font-size:13px;line-height:1.7;padding:14px;border-radius:8px}
.view-title{margin:4px 0 25px}
.view-title h1{font-family:"GA Arco",sans-serif;font-size:42px;line-height:1.08;letter-spacing:-.025em;font-weight:700}
.view-title p{font-size:14px;line-height:1.6;color:#a69db4;margin-top:8px}
.provider-details,.advanced-options,.technical-details{border-top:1px solid rgba(194,169,244,.15);margin-top:20px;padding-top:17px}
.provider-details summary,.advanced-options summary,.technical-details summary{display:flex;align-items:center;justify-content:space-between;gap:16px;cursor:pointer;list-style:none;color:#e8ddf6;font-weight:600;font-size:14px}
.provider-details summary::-webkit-details-marker,.advanced-options summary::-webkit-details-marker,.technical-details summary::-webkit-details-marker{display:none}
.provider-details summary:after,.advanced-options summary:after,.technical-details summary:after{content:"+";font-family:"IBM Plex Mono",monospace;font-size:18px;color:#bd9bf0}
.provider-details[open] summary:after,.advanced-options[open] summary:after,.technical-details[open] summary:after{content:"−"}
.provider-details .provider-content{padding-top:17px}
.advanced-options{margin-top:15px;padding-top:13px}
.advanced-options summary,.technical-details summary{font-size:12px;color:#b8adc8}
.advanced-options .form-grid{padding-top:14px}
.technical-details .status-list{padding-top:16px}
.trust-note{font-size:12px;line-height:1.6;color:#a69bb5;margin:18px 0 0}
#provider-select,#conversation-state{min-height:45px;display:flex;align-items:center}
#conversation-state{font-size:11px;overflow-wrap:anywhere}
#send-note{font-size:12px}
#plan-result .divider{margin:18px 0}
.hidden{display:none!important}
@media(min-width:1500px){.main{padding-left:48px;padding-right:48px}.hero{min-height:270px}.hero-content{padding-top:30px;padding-bottom:30px;max-width:1120px}.hero h1{font-size:52px}.layout{grid-template-columns:minmax(0,1.62fr) minmax(330px,.82fr)}}
@media(min-width:821px) and (max-width:1180px){.app{grid-template-columns:220px minmax(0,1fr)}.sidebar{padding-left:13px;padding-right:13px}.main{padding:22px 22px 56px}.layout{grid-template-columns:minmax(0,1.2fr) minmax(270px,.8fr);gap:15px}.card{padding:20px}.hero h1{font-size:42px}.stat-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:820px){.app{display:block}.sidebar{position:fixed;left:0;right:0;bottom:0;top:auto;width:100%;height:65px;min-height:0;padding:6px 9px;border-right:0;border-top:1px solid var(--line);display:block;background:rgba(10,8,19,.98)}.brand,.nav-label,.sidebar-bottom{display:none}.nav{display:flex;justify-content:space-around;gap:2px}.nav button{width:auto;min-width:0;padding:7px 9px;min-height:0;display:grid;justify-items:center;gap:1px;font-size:9px}.nav .ico{font-size:16px}.main{padding:16px 14px 88px}.topbar{margin-bottom:15px}.hero{min-height:220px}.hero-content{padding:24px 21px}.hero h1{font-size:34px}.hero p{font-size:14px}.layout{grid-template-columns:1fr}.form-grid{grid-template-columns:1fr 120px}.result-grid{grid-template-columns:1fr 1fr}.stat-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:440px){.form-grid{grid-template-columns:1fr}.hero h1{font-size:29px}.hero p{font-size:13px}.top-actions .icon-btn{padding:7px 9px}.stat-grid{grid-template-columns:repeat(2,1fr)}}

/* Legibilidade em telas desktop e superfícies de dados */
.status-row:not(:last-child){padding-bottom:11px;border-bottom:1px solid rgba(194,169,244,.10)}
#integrity{font-size:13px!important;line-height:1.65!important;color:#c9c0d6!important}
#send-result .result-block p{font-size:14px;line-height:1.72}
@media(min-width:821px){.main{overflow:visible}.layout,.layout>div,.card,.system-card{min-width:0;overflow:visible}.hero{width:100%}}
@media(min-width:821px) and (max-height:760px){
  .sidebar{overflow:visible;height:auto;min-height:100dvh;padding-top:18px;padding-bottom:14px}
  .brand{padding-bottom:24px}
  .nav-label{padding-top:7px;padding-bottom:7px}
  .nav{gap:3px}
  .nav button{min-height:39px;padding:8px 12px}
  .sidebar-note{display:none}
  .sidebar-bottom{display:none}
  .local-pill{padding:8px 10px}
  .hero{min-height:228px}
  .hero-content{padding-top:23px;padding-bottom:23px}
  .hero h1{font-size:clamp(44px,3.3vw,49px);line-height:1.06}
  .hero-meta{margin-top:15px}
  .topbar{margin-bottom:16px}
}
.field select{
  appearance:none;-webkit-appearance:none;padding-right:42px;
  background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 12 12'%3E%3Cpath d='m2.5 4.5 3.5 3 3.5-3' fill='none' stroke='%23bcaed0' stroke-width='1.4' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E");
  background-repeat:no-repeat;background-position:right 14px center;background-size:12px 12px
}
@media(min-width:821px) and (max-height:760px){
  .hero{min-height:210px;margin-bottom:15px}
  .hero-content{padding:18px 30px}
  .hero h1{font-size:clamp(42px,3vw,44px);line-height:1.04;margin:8px 0}
  .hero p{font-size:14px;line-height:1.42;max-width:760px}
  .hero-meta{margin-top:11px}
  .card{padding:21px}
  .card-title{margin-bottom:15px}
  .field{margin-bottom:12px}
  .field textarea{min-height:104px}
  .actions{margin-top:1px}
  .note{margin-top:9px}
}
/* NEXUS refinement 2026-11: preserve original content; simplify visual noise */
#view-home .hero{min-height:238px;margin-bottom:26px;border-radius:10px;background-position:center 46%;box-shadow:0 14px 38px rgba(0,0,0,.2)}
#view-home .hero:before{background:linear-gradient(90deg,rgba(8,7,15,.96) 0%,rgba(10,8,19,.79) 46%,rgba(10,8,19,.18) 100%),linear-gradient(0deg,rgba(8,7,15,.42),transparent 58%)}
#view-home .hero-content{padding:29px clamp(26px,3vw,44px);max-width:940px}
#view-home .hero h1{font-size:clamp(44px,3.3vw,51px);line-height:1.04;margin:10px 0 9px}
#view-home .hero p{font-size:15px;line-height:1.55;max-width:600px;color:#d4cddd}
#view-home .hero-meta{display:none}
#view-home .layout{grid-template-columns:minmax(0,1.55fr) minmax(285px,.82fr);gap:clamp(18px,2vw,28px);align-items:stretch}
#view-home .layout>div:first-child{display:flex;flex-direction:column;min-width:0}
#view-home .layout>div:last-child{min-width:0}
#view-home .layout>.system-card{align-self:stretch}
#view-home .card{padding:clamp(21px,2vw,27px);border-radius:9px;background:#100e19;box-shadow:0 10px 28px rgba(0,0,0,.12)}
#view-home .card-title{margin-bottom:20px}
#view-home .card-title h3{font-size:clamp(27px,2vw,31px)}
#view-home .card-title .pill{font-size:9px;padding:4px 7px}
#view-home .field{margin-bottom:15px}
#view-home .field label{font-size:11px}
#view-home .field select,#view-home .field textarea{font-size:15px}
#view-home .field textarea{min-height:116px}
#view-home .actions{margin-top:7px}
#view-home .note{max-width:660px}
#view-home .section-head{margin:26px 0 10px}
#view-home .section-head h2{font-size:26px}
#view-home .section-head p{display:none}
#view-home #stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:0;border-top:1px solid rgba(194,169,244,.16);border-bottom:1px solid rgba(194,169,244,.16);background:rgba(255,255,255,.012)}
#view-home #stats .stat{min-width:0;min-height:78px;padding:14px 15px;border:0;border-right:1px solid rgba(194,169,244,.13);border-radius:0;background:transparent}
#view-home #stats .stat:last-child{border-right:0}
#view-home #stats .stat b{font-size:27px}
#view-home #stats .stat span{font-size:11px;line-height:1.35}
#view-home .system-card{height:100%;display:flex;flex-direction:column;padding:24px 23px;background:rgba(16,14,25,.62);border-color:rgba(194,169,244,.14)}
#view-home .system-card .card-title h3{font-size:27px}
#view-home .system-card .card-title .pill{display:none}
#view-home #capability-status{gap:0}
#view-home #capability-status .status-row{padding:15px 0;border-bottom:1px solid rgba(194,169,244,.12);font-size:13px}
#view-home #capability-status .status-row:last-child{border-bottom:0}
#view-home #capability-status .status-row strong{font-size:11px;max-width:48%;white-space:normal}
#view-home .technical-details{margin-top:18px}
#view-home .trust-note{margin-top:auto;padding-top:22px;font-size:11px;color:#a99fb5}
@media(min-width:821px) and (max-width:1180px){
 #view-home .layout{grid-template-columns:minmax(0,1.3fr) minmax(255px,.8fr);gap:17px}
 #view-home .card{padding:20px}
 #view-home .hero{min-height:220px}
 #view-home .hero h1{font-size:43px}
 #view-home #stats .stat{padding:12px 10px}
}
@media(max-width:820px){
 #view-home .hero{min-height:205px}
 #view-home .hero-content{padding:24px 21px}
 #view-home .hero h1{font-size:36px}
 #view-home .layout{grid-template-columns:1fr;gap:15px}
 #view-home .system-card{height:auto}
 #view-home #stats{grid-template-columns:repeat(2,minmax(0,1fr))}
 #view-home #stats .stat:nth-child(2){border-right:0}
 #view-home #stats .stat:nth-child(-n+2){border-bottom:1px solid rgba(194,169,244,.13)}
}
@media(min-width:821px) and (max-height:760px){
 #view-home .hero{min-height:198px}
 #view-home .hero-content{padding-top:17px;padding-bottom:17px}
 #view-home .hero h1{font-size:41px}
 #view-home .field textarea{min-height:94px}
 #view-home .card{padding:19px}
}


/* Configurações: guia leve e progressivo, sem páginas administrativas no menu. */
.guide-details{margin-top:22px;padding:19px 22px;border:1px solid rgba(194,169,244,.17);border-radius:9px;background:rgba(16,14,25,.52)}
.guide-details>summary,.guide-entry>summary{display:flex;align-items:center;justify-content:space-between;gap:14px;cursor:pointer;list-style:none;color:#eee7f7;font-weight:600}
.guide-details>summary{font-family:"GA Arco",sans-serif;font-size:25px}
.guide-details summary::-webkit-details-marker,.guide-entry summary::-webkit-details-marker{display:none}
.guide-details>summary:after,.guide-entry>summary:after{content:"+";font-family:"IBM Plex Mono",monospace;font-size:19px;color:#bd9bf0}
.guide-details[open]>summary:after,.guide-entry[open]>summary:after{content:"−"}
.guide-summary-note{font:10px "IBM Plex Mono",monospace;color:#a69bb7;letter-spacing:.04em}
.guide-intro,.guide-copy{font-size:13px;line-height:1.7;color:#aaa1b7;max-width:850px;margin:14px 0}
.guide-entry{border-top:1px solid rgba(194,169,244,.13);padding:15px 0 3px;margin-top:14px}
.guide-entry>summary{font-size:14px}
.guide-module-list{padding-top:13px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:13px}
.guide-phase{min-width:0}
.guide-phase h4{font:10px "IBM Plex Mono",monospace;text-transform:uppercase;letter-spacing:.12em;color:#b79cda;margin:0 0 8px}
.guide-module{padding:11px 12px;border:1px solid rgba(194,169,244,.12);border-radius:7px;background:rgba(255,255,255,.015);margin-bottom:7px}
.guide-module-head{display:flex;align-items:flex-start;justify-content:space-between;gap:9px}
.guide-module-head strong{font-size:13px;color:#e9e1f1}
.guide-module-head .pill{font-size:9px;white-space:normal;text-align:right}
.guide-module p{font-size:11px;line-height:1.55;color:#a69db4;margin:6px 0 0}
.guide-facts{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px;margin:13px 0}
.guide-fact{border:1px solid rgba(194,169,244,.13);border-radius:7px;padding:11px}
.guide-fact span{display:block;font-size:10px;color:#a69bb5}
.guide-fact strong{display:block;font-size:13px;color:#e5d9f3;margin-top:4px}
.guide-note{font-size:12px;line-height:1.6;color:#aaa1b7;padding:10px 0}
.guide-pending-title{font:10px "IBM Plex Mono",monospace;text-transform:uppercase;letter-spacing:.1em;color:#a995c5;margin-top:8px}
.guide-pending-item{display:flex;justify-content:space-between;gap:12px;padding:8px 0;border-bottom:1px solid rgba(194,169,244,.09);font-size:11px}
.guide-pending-item strong{color:#d8cce5;font-weight:500}
.guide-pending-item span{color:#bda6dc;text-align:right}
@media(max-width:820px){.guide-details{padding:16px}.guide-module-list{grid-template-columns:1fr}.guide-facts{grid-template-columns:1fr}.guide-summary-note{font-size:9px}}


/* NEXUS — home focada, agente vetorial e movimento sutil. */
#view-home .home-shell{width:min(100%,1160px);margin:0 auto}
#view-home .home-hero{min-height:204px;margin:0 0 22px;border:1px solid rgba(194,169,244,.2);border-radius:12px;background-position:center 48%;box-shadow:0 18px 42px rgba(0,0,0,.2)}
#view-home .home-hero:before{background:linear-gradient(90deg,rgba(8,7,15,.97) 0%,rgba(10,8,19,.88) 49%,rgba(10,8,19,.38) 100%),linear-gradient(0deg,rgba(8,7,15,.56),transparent 58%)}
#view-home .home-hero .hero-content{max-width:760px;padding:27px 32px;z-index:2}
#view-home .home-hero h1{font:500 clamp(34px,3.2vw,44px)/1.08 "GA Arco",sans-serif;letter-spacing:-.035em;margin:9px 0 10px}
#view-home .home-hero h1 span{background:linear-gradient(100deg,#e4d5ff,#b58af5 72%,#a7dce2);background-clip:text;-webkit-background-clip:text;color:transparent}
#view-home .home-hero p{font-size:14px;line-height:1.55;color:#c8bfd4;max-width:480px}
#view-home .agent-figure{position:absolute;right:clamp(28px,7vw,100px);top:50%;width:164px;height:174px;transform:translateY(-50%);display:grid;place-items:center;z-index:1;pointer-events:none}
#view-home .agent-figure svg{position:relative;z-index:2;width:138px;height:154px;overflow:visible;filter:drop-shadow(0 10px 20px rgba(0,0,0,.34));animation:nexus-agent-float 4.8s ease-in-out infinite}
#view-home .agent-aura{position:absolute;width:125px;height:125px;border-radius:50%;background:radial-gradient(circle,rgba(174,124,255,.18),rgba(174,124,255,.035) 58%,transparent 72%);filter:blur(2px);animation:nexus-aura 3.6s ease-in-out infinite}
#view-home .agent-orbit{position:absolute;border:1px solid rgba(194,169,244,.23);border-radius:50%;width:158px;height:62px;transform:rotate(-28deg);animation:nexus-orbit 10s linear infinite}
#view-home .agent-orbit.orbit-two{width:148px;height:92px;transform:rotate(55deg);border-color:rgba(141,211,218,.2);animation-duration:14s;animation-direction:reverse}
#view-home .workbench{width:min(100%,900px);margin:0 auto;padding:clamp(21px,3vw,34px);border:1px solid rgba(194,169,244,.19);border-radius:11px;background:linear-gradient(145deg,#12101c 0%,#100e19 100%);box-shadow:0 16px 42px rgba(0,0,0,.16)}
#view-home .workbench-heading{margin-bottom:24px}
#view-home .workbench-kicker{font:10px "IBM Plex Mono",monospace;letter-spacing:.14em;color:#b99bdf}
#view-home .workbench-heading h2{font:500 clamp(25px,2.5vw,32px)/1.15 "GA Arco",sans-serif;letter-spacing:-.025em;margin:7px 0 0;color:#f5f0ff}
#view-home .workbench .field{margin-bottom:17px;gap:7px}
#view-home .workbench .field label{font:11px "IBM Plex Mono",monospace;letter-spacing:.055em;color:#c1b7d0;text-transform:uppercase}
#view-home .workbench .field select,#view-home .workbench .field textarea,#view-home .workbench .field input{font:14px "IBM Plex Sans",sans-serif;background:#0b0912;border:1px solid rgba(194,169,244,.22);border-radius:7px;padding:12px 13px}
#view-home .workbench .field select{min-height:45px}
#view-home .workbench .field textarea{min-height:112px;resize:vertical;line-height:1.6}
#view-home .workbench .field textarea::placeholder{color:#81788e}
#view-home .workbench .field select:focus,#view-home .workbench .field textarea:focus{border-color:rgba(181,138,245,.72);box-shadow:0 0 0 3px rgba(147,94,220,.11);outline:none}
#view-home .field-hint{font-size:11px;color:#8e849e;line-height:1.45;margin:0}
#view-home .prompt-suggestions{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:1px 0 21px}
#view-home .prompt-suggestions>span{font:10px "IBM Plex Mono",monospace;color:#9288a0;margin-right:3px}
#view-home .prompt-suggestions button{border:1px solid rgba(194,169,244,.16);background:rgba(255,255,255,.025);color:#c8bfd5;border-radius:5px;padding:6px 9px;font-size:11px;transition:background .22s,border-color .22s,transform .22s}
#view-home .prompt-suggestions button:hover{background:rgba(174,124,255,.09);border-color:rgba(194,169,244,.38);transform:translateY(-1px)}
#view-home .workbench-footer{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;padding-top:17px;border-top:1px solid rgba(194,169,244,.12)}
#view-home .local-note{display:flex;align-items:center;gap:8px;font-size:11px;color:#948ba0}
#view-home .local-note-dot{width:6px;height:6px;border-radius:50%;background:#8fe0ba;box-shadow:0 0 9px rgba(143,224,186,.52)}
#view-home .workbench .actions{display:flex;align-items:center;gap:15px;margin:0}
#view-home .workbench .primary{font-size:13px;padding:11px 16px;border-radius:6px;transition:transform .2s,filter .2s,box-shadow .2s}
#view-home .workbench .primary:not(:disabled):hover{transform:translateY(-1px);box-shadow:0 7px 18px rgba(116,70,182,.2)}
#view-home .workbench .primary:disabled{opacity:.45;cursor:not-allowed}
#view-home .text-action{border:0;background:transparent;padding:8px 2px;color:#9f96ae;font-size:12px}
#view-home .text-action:hover{color:#e5d8f7}
#view-home .advanced-drawer{margin-top:17px}
#view-home .advanced-options{border-top:1px solid rgba(194,169,244,.11);padding-top:13px}
#view-home .advanced-options>summary,#view-home .provider-details>summary,#view-home .workspace-details>summary,#view-home .technical-details>summary{display:flex;justify-content:space-between;align-items:center;gap:12px;list-style:none;cursor:pointer;color:#a79bb8;font-size:11px}
#view-home .advanced-options>summary::-webkit-details-marker,#view-home .provider-details>summary::-webkit-details-marker,#view-home .workspace-details>summary::-webkit-details-marker,#view-home .technical-details>summary::-webkit-details-marker{display:none}
#view-home .advanced-options>summary:after,#view-home .provider-details>summary:after,#view-home .workspace-details>summary:after,#view-home .technical-details>summary:after{content:"+";font:16px "IBM Plex Mono",monospace;color:#b99bdf}
#view-home .advanced-options[open]>summary:after,#view-home .provider-details[open]>summary:after,#view-home .workspace-details[open]>summary:after,#view-home .technical-details[open]>summary:after{content:"−"}
#view-home .advanced-options .form-grid{margin-top:16px}
#view-home .advanced-options .field{margin-bottom:12px}
#view-home .provider-details{margin-top:10px;border-top:1px solid rgba(194,169,244,.1);padding-top:12px}
#view-home .provider-details>summary{color:#b7a9cb}
#view-home .provider-content{padding-top:15px}
#view-home .provider-content .tag{display:inline-flex;align-items:center;min-height:42px}
#view-home .workspace-details{width:min(100%,900px);margin:17px auto 0;padding:0 2px}
#view-home .workspace-details>summary{padding:11px 2px;color:#aaa0b8;font-size:11px}
#view-home .workspace-details-hint{font-size:10px;color:#81788d;margin-left:auto}
#view-home .workspace-details-grid{display:grid;grid-template-columns:1fr 1fr;gap:20px;padding:15px 0 3px}
#view-home .workspace-details-grid .section-head{margin:0 0 12px}
#view-home .workspace-details-grid .section-head h2{font:500 21px "GA Arco",sans-serif}
#view-home .workspace-capabilities{min-width:0;border-left:1px solid rgba(194,169,244,.13);padding-left:20px}
#view-home .workspace-capabilities .status-list{gap:0}
#view-home .workspace-capabilities .status-row{padding:9px 0;border-bottom:1px solid rgba(194,169,244,.09);font-size:11px}
#view-home .workspace-capabilities .status-row strong{font-size:10px}
#view-home .workspace-capabilities .technical-details{margin-top:12px}
#view-home #stats{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
#view-home #stats .stat{min-height:65px;padding:10px;border:1px solid rgba(194,169,244,.12);border-radius:6px;background:rgba(255,255,255,.015)}
#view-home #stats .stat b{font:500 24px "GA Arco",sans-serif}
#view-home #stats .stat span{font-size:10px;color:#9b92a8}
#view-home .planning-state{display:flex;align-items:center;gap:15px;padding:18px;border:1px solid rgba(194,169,244,.16);border-radius:8px;background:rgba(174,124,255,.035);color:#c8bfd7;font-size:12px}
#view-home .planning-state .agent-figure{position:relative;top:auto;right:auto;transform:none;width:58px;height:58px;flex:none}
#view-home .planning-state .agent-figure svg{width:43px;height:48px;animation-duration:1.8s}
#view-home .planning-state .agent-aura{width:42px;height:42px}
#view-home .planning-state .agent-orbit{width:56px;height:24px;border-color:rgba(194,169,244,.27);animation-duration:1.6s}
#view-home .planning-state .agent-orbit.orbit-two{width:53px;height:34px;animation-duration:2.1s}
#view-home .result{animation:nexus-result-in .38s cubic-bezier(.2,.8,.2,1) both}
#sync-indicator{display:flex;align-items:center;gap:8px;color:#a99eb8;font-size:10px;margin-right:7px}
#sync-indicator .sync-agent{width:22px;height:22px;position:relative;display:grid;place-items:center}
#sync-indicator .sync-agent:before{content:"";position:absolute;inset:1px;border:1px solid rgba(194,169,244,.24);border-radius:50%;animation:nexus-orbit 1.8s linear infinite}
#sync-indicator .sync-agent:after{content:"";width:6px;height:6px;border-radius:50%;background:#c6a7ff;box-shadow:0 0 10px rgba(198,167,255,.6);animation:nexus-aura 1.2s ease-in-out infinite}
#sync-indicator.sync-finished{opacity:0;transition:opacity .22s ease}
#view-home.view-entering,#view-projects.view-entering,#view-memory.view-entering,#view-settings.view-entering{animation:nexus-view-in .32s cubic-bezier(.2,.8,.2,1) both}
@keyframes nexus-agent-float{0%,100%{transform:translateY(0) rotate(-1deg)}50%{transform:translateY(-7px) rotate(1deg)}}
@keyframes nexus-aura{0%,100%{opacity:.48;transform:scale(.92)}50%{opacity:1;transform:scale(1.08)}}
@keyframes nexus-orbit{to{transform:rotate(332deg)}}
@keyframes nexus-result-in{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:translateY(0)}}
@keyframes nexus-view-in{from{opacity:0;transform:translateY(7px);filter:blur(2px)}to{opacity:1;transform:translateY(0);filter:blur(0)}}
@media(max-width:820px){
 #view-home .home-hero{min-height:185px}
 #view-home .home-hero .hero-content{padding:23px 20px;max-width:78%}
 #view-home .home-hero h1{font-size:clamp(29px,6vw,37px)}
 #view-home .home-hero p{font-size:12px}
 #view-home .agent-figure{right:2px;width:124px;height:140px}
 #view-home .agent-figure svg{width:103px;height:120px}
 #view-home .agent-orbit{width:118px;height:48px}
 #view-home .agent-orbit.orbit-two{width:112px;height:72px}
 #view-home .workbench{padding:21px 18px}
 #view-home .workbench-heading{margin-bottom:19px}
 #view-home .prompt-suggestions{gap:6px}
 #view-home .prompt-suggestions>span{width:100%}
 #view-home .workspace-details-grid{grid-template-columns:1fr}
 #view-home .workspace-capabilities{border-left:0;border-top:1px solid rgba(194,169,244,.13);padding:16px 0 0}
}
@media(max-width:480px){
 #view-home .home-hero{min-height:176px}
 #view-home .home-hero .hero-content{max-width:74%;padding:20px 15px}
 #view-home .home-hero h1{font-size:28px}
 #view-home .home-hero p{font-size:11px}
 #view-home .agent-figure{right:-14px;width:112px;height:126px;opacity:.9}
 #view-home .agent-figure svg{width:92px;height:106px}
 #view-home .workbench-footer{align-items:flex-start}
 #view-home .workbench-footer .actions{width:100%;justify-content:flex-end}
 #view-home .workbench .primary{font-size:12px;padding:11px 13px}
 #view-home .workspace-details-hint{max-width:53%;text-align:right}
}
/* Conversas anteriores: lista compacta e histórico para retomada. */
#view-home .conversation-panel .result-top h4,#conversation-history .result-top h4{margin:0}
#view-home .conversation-row{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}
#view-home .conversation-row>div{min-width:0}
#view-home .conversation-row strong{overflow-wrap:anywhere}
#view-home .conversation-row .secondary{flex:none;padding:8px 12px}
#view-home .conversation-row .note{margin-top:6px}
#view-home .conversation-panel code,#conversation-history code{font:11px "IBM Plex Mono",monospace;overflow-wrap:anywhere}
#conversation-history p{white-space:pre-wrap;overflow-wrap:anywhere}
#conversation-history:focus{outline:2px solid rgba(181,138,245,.6);outline-offset:2px}
@media(prefers-reduced-motion:reduce){
 #view-home .agent-figure svg,#view-home .agent-aura,#view-home .agent-orbit,#sync-indicator .sync-agent:before,#sync-indicator .sync-agent:after{animation:none!important}
 #view-home .prompt-suggestions button,#view-home .workbench .primary,#sync-indicator{transition:none!important}
 #view-home.view-entering,#view-projects.view-entering,#view-memory.view-entering,#view-settings.view-entering,#view-home .result{animation:none!important}
}

.nav .nav-link{width:100%;text-align:left;border:1px solid transparent;background:transparent;color:var(--muted);padding:11px 12px;border-radius:10px;display:flex;align-items:center;gap:12px;transition:.18s;font-size:14px}
.nav .nav-link:hover{background:rgba(174,124,255,.07);color:var(--text);border-color:transparent}
.nav .nav-link .ico{width:18px;text-align:center;color:#a98bdf;font-size:17px}
@media(max-width:820px){.nav .nav-link{width:auto;min-width:0;padding:7px 9px;display:grid;justify-items:center;gap:1px;font-size:9px;text-align:center}.nav .nav-link .ico{font-size:16px}}
.rb-hint{font-size:12px;color:#a89cbc;margin:4px 0 0}.rb-error{font-size:12px;color:#ed8d9a;margin:4px 0 0}
input[aria-invalid="true"],textarea[aria-invalid="true"],select[aria-invalid="true"]{border-color:#ed8d9a!important}
.rb-argv{display:block;font-family:"IBM Plex Mono",ui-monospace,monospace;font-size:12px;word-break:break-all;background:#0b0912;border:1px solid rgba(194,169,244,.18);padding:8px 10px;border-radius:6px;margin:6px 0}
.rb-check{display:flex;gap:8px;align-items:flex-start;font-size:13px;margin:8px 0}.rb-check input{margin-top:3px}
.rb-step{border-top:1px solid rgba(194,169,244,.12);padding:10px 0}
.error-box{border:1px solid rgba(255,107,107,.45);background:rgba(255,107,107,.08);color:#ffb3b3;border-radius:8px;padding:10px 12px;font-size:12px;margin-bottom:12px}
.nav-more-group{display:contents}.nav .nav-more-btn{display:none}
@media(max-width:820px){.nav .nav-more-btn{display:grid;width:auto;min-width:0;padding:7px 9px;justify-items:center;gap:1px;font-size:9px;border:1px solid transparent;background:transparent;color:var(--muted);border-radius:10px;cursor:pointer}.nav-more-btn.active{color:#f3ecff;border-color:rgba(181,138,245,.45);background:rgba(140,91,208,.16)}
.nav-more-group{display:none;position:fixed;right:10px;bottom:74px;z-index:30;flex-direction:column;gap:4px;min-width:210px;padding:8px;background:#130f21;border:1px solid rgba(194,169,244,.24);border-radius:12px;box-shadow:0 14px 40px rgba(0,0,0,.45)}
.sidebar.more-open .nav-more-group{display:flex}
.nav-more-group button{display:flex!important;align-items:center;gap:12px;min-height:44px;padding:0 12px!important;font-size:14px!important;text-align:left;width:100%!important}
.nav button,.nav-link,.nav-more-btn{min-height:52px}}
</style>
</head>
<body>
<div class="app">
<aside class="sidebar">
  <div class="brand"><div class="brand-mark">N</div><div><strong>NEXUS</strong><small>INTELIGÊNCIA DE PROJETOS</small></div></div>
  <div class="nav-label">WORKSPACE</div>
  <nav class="nav" id="nav">
    <button class="active" data-view="home"><span class="ico">⌂</span>Início</button>
    <button data-view="projects"><span class="ico">◫</span>Projetos</button>
    <div class="nav-more-group" id="nav-more-group" role="group" aria-label="Mais seções">
      <button data-view="memory"><span class="ico">◎</span>Memória</button>
      <button data-view="settings"><span class="ico">⚙</span>Configurações</button>
      <button data-view="integrations"><span class="ico">⇄</span>Integrações</button>
    </div>
    <button type="button" class="nav-more-btn" id="nav-more" aria-expanded="false" aria-controls="nav-more-group"><span class="ico">⋯</span>Mais</button>
  </nav>
  <div class="sidebar-bottom"><div class="nav-label">CONEXÃO</div><div class="local-pill"><span class="dot"></span><span>Núcleo local ativo</span></div><p class="sidebar-note">Seus dados permanecem no workspace local. Envio externo exige API BYOK e confirmação humana.</p></div>
</aside>
<main class="main">
  <div class="topbar"><div class="breadcrumb">NEXUS <span class="dim">/</span> <b id="crumb">Início</b></div><div class="top-actions"><div id="sync-indicator" class="hidden" role="status"><span class="sync-agent"></span><span id="sync-label">Sincronizando o workspace…</span></div><button class="icon-btn" id="refresh">↻ Atualizar</button><div class="avatar">NX</div></div></div>
  <section id="view-home">
    <div class="home-shell">
      <div class="hero home-hero">
        <div class="hero-content">
          <div class="eyebrow">NEXUS / WORKSPACE INTELIGENTE</div>
          <h1>Não recomece do zero.<br><span>O contexto continua.</span></h1>
          <p>Transforme o que você tem em mente no próximo passo concreto.</p>
        </div>
        <div class="agent-figure agent-idle" aria-hidden="true">
          <span class="agent-aura"></span><span class="agent-orbit orbit-one"></span><span class="agent-orbit orbit-two"></span>
          <svg viewBox="0 0 200 220" role="presentation">
            <path d="M100 28V47" fill="none" stroke="#c7a9ff" stroke-width="3" stroke-linecap="round"/>
            <circle cx="100" cy="23" r="5" fill="#c7a9ff"/>
            <path d="M52 88H38M148 88h14" fill="none" stroke="#9c80ca" stroke-width="5" stroke-linecap="round"/>
            <rect x="54" y="47" width="92" height="80" rx="29" fill="#20192f" stroke="#b99bdf" stroke-width="2"/>
            <ellipse cx="81" cy="84" rx="7" ry="9" fill="#c9aaff"/>
            <ellipse cx="119" cy="84" rx="7" ry="9" fill="#c9aaff"/>
            <path d="M88 105Q100 113 112 105" fill="none" stroke="#a989d7" stroke-width="2.5" stroke-linecap="round"/>
            <rect x="70" y="132" width="60" height="53" rx="21" fill="#2a203d" stroke="#9275bd" stroke-width="2"/>
            <rect x="88" y="145" width="24" height="17" rx="7" fill="#b795ed" fill-opacity=".32" stroke="#c9aaff" stroke-opacity=".8"/>
            <path d="M70 145L53 158M130 145l17 13" fill="none" stroke="#a88acb" stroke-width="7" stroke-linecap="round"/>
            <path d="M85 184l-5 13M115 184l5 13" fill="none" stroke="#a88acb" stroke-width="7" stroke-linecap="round"/>
            <circle cx="53" cy="159" r="5" fill="#c3a4f2"/>
            <circle cx="147" cy="159" r="5" fill="#c3a4f2"/>
          </svg>
        </div>
      </div>

      <section class="workbench" aria-labelledby="workbench-title">
        <div class="workbench-heading">
          <span class="workbench-kicker">SEU PRÓXIMO PASSO</span>
          <h2 id="workbench-title">O que vamos fazer avançar?</h2>
        </div>
        <div class="field">
          <label for="project">Escolha um projeto</label>
          <select id="project"><option value="">Carregando projetos…</option></select>
          <p class="field-hint" id="project-hint">Carregando os projetos do workspace…</p>
        </div>
        <div class="field goal-field">
          <label for="goal">Qual resultado você quer alcançar?</label>
          <textarea id="goal" placeholder="Descreva o que precisa acontecer. Pode começar do seu jeito; o NEXUS organiza o contexto."></textarea>
        </div>
        <div class="prompt-suggestions" aria-label="Ideias para começar">
          <span>Comece por</span>
          <button type="button" data-prompt="Quero planejar a próxima entrega deste projeto e entender as dependências.">Planejar uma entrega</button>
          <button type="button" data-prompt="Quero investigar um problema, encontrar possíveis causas e definir como validar a correção.">Investigar um problema</button>
          <button type="button" data-prompt="Quero propor uma melhoria para este projeto e organizar sua implementação.">Criar uma melhoria</button>
        </div>
        <div class="workbench-footer">
          <span class="local-note"><span class="local-note-dot"></span>Planejamento local. Nenhum envio externo nesta etapa.</span>
          <div class="actions">
            <button class="text-action" id="clear" type="button">Limpar</button>
            <button class="primary" id="plan" type="button">Analisar e planejar <span aria-hidden="true">↗</span></button>
          </div>
        </div>
        <div id="plan-result" class="result hidden" aria-live="polite"></div>

        <div class="advanced-drawer">
          <details class="advanced-options">
            <summary>Opções avançadas</summary>
            <div class="form-grid">
              <div class="field"><label for="strategy">Estratégia</label><select id="strategy"><option value="qualidade_maxima">Qualidade máxima</option><option value="equilibrado">Equilibrado</option><option value="economico">Econômico</option></select></div>
              <div class="field"><label for="tokens">Limite de tokens</label><input id="tokens" type="number" min="300" max="100000" step="100" value="6000"></div>
            </div>
            <details class="provider-details">
              <summary><span>Conectar um modelo externo</span><span class="pill warn">API / BYOK</span></summary>
              <div class="provider-content">
                <div class="form-grid">
                  <div class="field"><label for="provider-select">Provedor disponível</label><select id="provider-select"><option value="">Nenhum conector autenticado</option></select></div>
                  <div class="field"><label>Conversa</label><div id="conversation-state" class="tag">Nova conversa</div></div>
                </div>
                <div class="field"><label for="send-message">Mensagem para o modelo</label><textarea id="send-message" placeholder="O objetivo acima será usado quando esta mensagem ficar vazia."></textarea></div>
                <div class="actions"><button class="primary" id="send" disabled>Enviar com confirmação ↗</button><button class="secondary" id="new-conversation" disabled>Nova conversa</button></div>
                <div class="note" id="send-note">O envio só fica disponível quando existe um provedor configurado. Cada envio exige sua confirmação.</div>
                <div id="send-result" class="result hidden"></div>
                <section class="result-block conversation-panel" aria-labelledby="conversation-list-title">
                  <div class="result-top"><h4 id="conversation-list-title">Conversas anteriores deste projeto</h4><button class="secondary" id="conversation-refresh" type="button">Atualizar lista</button></div>
                  <div id="conversation-list" aria-live="polite" aria-busy="false"><p>Escolha um projeto para ver as conversas registradas.</p></div>
                </section>
                <div id="conversation-history" class="result-block hidden" tabindex="-1" aria-live="polite" aria-labelledby="conversation-history-title"></div>
              </div>
            </details>
          </details>
        </div>
      </section>

      <details class="workspace-details">
        <summary><span>Estado do workspace</span><span class="workspace-details-hint">Informações técnicas e capacidades</span></summary>
        <div class="workspace-details-grid">
          <div><div class="section-head"><div><h2>Visão geral</h2></div></div><div class="stat-grid" id="stats"><div class="stat"><b>—</b><span>Projetos</span></div><div class="stat"><b>—</b><span>Registros locais</span></div><div class="stat"><b>—</b><span>Métricas locais</span></div><div class="stat"><b>—</b><span>Aprovações pendentes</span></div></div></div>
          <div class="workspace-capabilities">
            <div class="section-head"><div><h2>Capacidades ativas</h2></div></div>
            <div class="status-list" id="capability-status"></div>
            <details class="technical-details"><summary>Indicadores do workspace</summary><div class="status-list" id="system-status"><div class="status-row"><span>Consultando dados locais…</span><strong>—</strong></div></div></details>
          </div>
        </div>
      </details>
    </div>
  </section>
  <section id="view-projects" class="hidden">
    <div class="view-title"><h1>Projetos</h1><p>Um registro central para organizar o trabalho de todas as áreas do NEXUS.</p></div>
    <section class="card" style="margin-bottom:18px">
      <div class="card-title"><h3>Criar projeto</h3><span class="pill good">REGISTRO CENTRAL</span></div>
      <form id="create-project-form">
        <div class="form-grid">
          <div class="field"><label for="new-project-name">Nome do projeto</label><input id="new-project-name" name="name" maxlength="120" required placeholder="Ex.: Plataforma Web"></div>
          <div class="field"><label for="new-project-path">Pasta / repositório (opcional)</label><input id="new-project-path" name="path" maxlength="1000" placeholder="/home/usuario/projeto"></div>
        </div>
        <div class="field"><label for="new-project-description">Descrição</label><textarea id="new-project-description" name="description" maxlength="4000" rows="3" placeholder="Qual é o objetivo deste projeto e o que deve ficar organizado aqui?"></textarea></div>
        <div class="actions"><button class="primary" id="create-project-button" type="submit">Criar projeto ↗</button><span class="note" id="create-project-message" role="status">O projeto ficará disponível no Planejador, na Memória e nas áreas que usam o registro central.</span></div>
      </form>
    </section>
    <div class="section-head"><div><h2>Seus projetos</h2><p id="project-count">Projetos deste workspace</p></div><button class="secondary" id="projects-refresh" type="button">Atualizar</button></div>
    <div id="project-list" class="project-grid"><div class="empty">Carregando projetos…</div></div>
    <section id="project-detail" class="card hidden" style="margin-top:18px" aria-live="polite"></section>
  </section>
  <section id="view-memory" class="hidden"><div class="view-title"><h1>Memória contextual</h1><p>Busca nos registros locais. Resultados são filtrados pelo projeto selecionado.</p></div><div class="card"><div class="search-bar"><input class="search-input" id="memory-query" placeholder="Pesquisar decisões, requisitos, evidências…"><button class="primary" id="memory-search">Buscar</button></div><div class="field"><label for="memory-project">Escopo do projeto</label><select id="memory-project"><option value="">Todos os projetos</option></select></div><div id="memory-results" class="entity-list"><div class="empty">Digite uma busca para consultar a memória.</div></div></div></section>
  <section id="view-settings" class="hidden">
    <div class="view-title"><h1>Configurações</h1><p>Ambiente, conexões e um guia rápido para entender o que o NEXUS já oferece.</p></div>
    <section class="card">
      <div class="card-title"><h3>Ambiente</h3><span class="pill good">WORKSPACE LOCAL</span></div>
      <div class="status-list" id="settings-list"></div>
      <div class="divider"></div>
      <div class="warning-box">Esta tela não edita credenciais nem altera permissões. Configure as API keys no ambiente local e reinicie o NEXUS; cada envio exige confirmação explícita.</div>
    </section>
    <details class="guide-details">
      <summary><span>Guia do NEXUS</span><span class="guide-summary-note">Módulos, fases e segurança</span></summary>
      <p class="guide-intro">Uma visão resumida do que existe no sistema, para que serve e o que ainda depende de configuração. Os estados abaixo vêm do runtime atual.</p>
      <details class="guide-entry">
        <summary>O que o NEXUS contém</summary>
        <div id="agent-list" class="guide-module-list"><div class="empty">Consultando os módulos do workspace…</div></div>
      </details>
      <details class="guide-entry">
        <summary>Segurança e correções <span class="pill off" id="issue-count">—</span></summary>
        <p class="guide-copy">O planejamento e a memória usam o workspace local. O envio a provedores externos é uma etapa separada, com confirmação explícita. A disponibilidade de conectores depende da configuração local.</p>
        <div class="guide-facts">
          <div class="guide-fact"><span>Integridade do armazenamento</span><strong id="integrity">Consultando…</strong></div>
          <div class="guide-fact"><span>Aprovações pendentes</span><strong id="approval-count">—</strong></div>
          <div class="guide-fact"><span>Conectores disponíveis</span><strong id="connector-count">—</strong></div>
        </div>
        <div id="approvals" class="guide-note"></div>
        <div class="guide-pending-title">Capacidades que ainda exigem configuração ou integração</div>
        <div id="issues" class="guide-note"><span>Consultando o estado dos módulos…</span></div>
      </details>
    </details>
  </section>
  <section id="view-integrations" class="hidden">
    <div class="view-title"><h1>Integrações</h1><p>Conectores reais, credenciais cifradas no cofre local, autorização por projeto/agente e histórico de uso. Nenhuma integração aparece como funcional sem ter sido testada.</p></div>
    <div class="card" id="vault-banner" aria-live="polite"><div class="empty">Consultando o cofre de credenciais…</div></div>
    <div class="section-head"><div><h2>Integrações disponíveis</h2><p id="integration-count">—</p></div><button class="secondary" id="integrations-refresh" type="button">Atualizar</button></div>
    <div id="integration-list" class="project-grid"><div class="empty">Carregando integrações…</div></div>
    <section id="integration-detail" class="card hidden" style="margin-top:18px" aria-live="polite"></section>
    <div class="section-head"><div><h2>Orquestrador de integrações</h2><p>Descreva o objetivo: o NEXUS escolhe as integrações prontas e mostra o que está bloqueado, com o motivo real.</p></div></div>
    <div class="card">
      <div class="field"><label for="integration-objective">Objetivo</label><input id="integration-objective" maxlength="2000" placeholder="Ex.: Analise meu repositório e corrija os problemas de segurança."></div>
      <div class="actions"><button class="primary" id="integration-plan" type="button">Selecionar integrações automaticamente</button></div>
      <div id="integration-plan-result"></div>
    </div>
  </section>
  <footer class="note app-footer" style="margin-top:28px">NEXUS __NEXUS_VERSION__ · seus dados ficam neste servidor</footer>
</main>
</div>
<script>
const $=id=>document.getElementById(id);
const CSRF_TOKEN = "__NEXUS_CSRF_TOKEN__";
const state={projects:[],entities:[],metrics:[],approvals:[],integrity:null,status:null,view:"home",plan:null,conversation_id:null,prepared:null,reviewed:false,conversations:[]};
const names={home:"Início",projects:"Projetos",memory:"Memória",settings:"Configurações",integrations:"Integrações"};
function esc(v){return String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
async function api(path){const r=await fetch(path,{cache:"no-store"});const d=await r.json();if(!r.ok)throw new Error(d.error||"Falha na consulta");return d;}
async function postApi(path,payload){const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json","X-Nexus-CSRF":CSRF_TOKEN},credentials:"same-origin",cache:"no-store",body:JSON.stringify(payload)});const d=await r.json();if(!r.ok)throw new Error(d.error||"Falha na operação");return d;}
const AUTO_PROVIDERS=["anthropic","openai","claude_code"];
function updateSendButton(){const available=(state.status?.providers||[]).some(p=>AUTO_PROVIDERS.includes(p.name)&&p.available);const manual=state.prepared?.mode==="manual";$("send").disabled=!available||!state.prepared||!state.reviewed||manual;$("send").classList.toggle("hidden",manual);const rec=$("manual-record");if(rec)rec.disabled=!state.prepared||!state.reviewed||!$("manual-response").value.trim();}
function clearPreparedPreview(){const preview=$("plan-result").querySelector(".prepared-review");if(preview)preview.remove();}
function invalidatePrepared(){if(!state.prepared)return;state.prepared=null;state.reviewed=false;updateSendButton();const result=$("plan-result");clearPreparedPreview();if(!result.classList.contains("hidden"))result.innerHTML+='<div class="warning-box">Os dados do envio mudaram. Faça um novo planejamento para gerar outro pacote.</div>';}
function projectLabel(p){return p.name||p.title||p.display_name||p.slug||"Projeto";}
function setView(view){
  if(!names[view]||view===state.view)return;
  const apply=()=>{
    state.view=view;
    Object.keys(names).forEach(k=>$("view-"+k).classList.toggle("hidden",k!==view));
    document.querySelectorAll("#nav button[data-view]").forEach(b=>b.classList.toggle("active",b.dataset.view===view));
    $("nav-more").classList.toggle("active",["memory","settings","integrations"].includes(view));setNavMore(false);
    $("crumb").textContent=names[view];
    if(view==="projects")renderProjects();
    if(view==="settings")renderSettings();
    if(view==="integrations")loadIntegrations();
  };
  if(document.startViewTransition){const t=document.startViewTransition(apply);t.ready.catch(()=>{});t.finished.catch(()=>{});}
  else{
    apply();
    const panel=$("view-"+view);
    panel.classList.remove("view-entering");void panel.offsetWidth;panel.classList.add("view-entering");
    panel.addEventListener("animationend",()=>panel.classList.remove("view-entering"),{once:true});
  }
}
function selectOptions(){
  const html=state.projects.map(p=>'<option value="'+esc(p.slug)+'">'+esc(projectLabel(p))+'</option>').join("");
  const previous=$("project").value;
  $("project").innerHTML=html||'<option value="">Nenhum projeto identificado</option>';
  if(previous&&state.projects.some(p=>p.slug===previous))$("project").value=previous;
  $("memory-project").innerHTML='<option value="">Todos os projetos</option>'+html;
  $("project").disabled=state.projects.length===0;
  $("plan").disabled=state.projects.length===0;
  $("project-hint").textContent=state.projects.length
    ?state.projects.length+" projeto(s) disponível(is) neste workspace."
    :"Nenhum projeto registrado ainda. Registre um projeto no workspace para começar.";
}
function renderHome(){
  $("stats").innerHTML=[[state.projects.length,"Projetos"],[state.entities.length,"Registros locais"],[state.metrics.length,"Métricas locais"],[state.approvals.length,"Aprovações pendentes"]].map(x=>'<div class="stat"><b>'+x[0]+'</b><span>'+x[1]+'</span></div>').join("");
  const s=state.status||{};
  $("system-status").innerHTML=[["Banco local",s.integrity_ok?"Íntegro":s.integrity_ok===false?"Verificar":"Indisponível"],["Projetos indexados",state.projects.length],["Catálogo de modelos",(s.model_count??0)+" cadastrados"],["Modelos recomendáveis",(s.recommendable_count??0)+" verificados"]].map(x=>'<div class="status-row"><span>'+esc(x[0])+'</span><strong>'+esc(x[1])+'</strong></div>').join("");
  const module=id=>(s.modules||[]).find(m=>m.id===id)||{};
  const rows=[["Memória por projeto",module("context")],["Roteamento inteligente",module("router")],["Planner avançado",module("planner")],["Envio a Claude/ChatGPT",module("external")]];
  $("capability-status").innerHTML=rows.map(([label,m])=>{const tone=m.tone||"off";const color=tone==="good"?"var(--green)":tone==="warn"?"var(--amber)":"var(--dim)";return '<div class="status-row"><span class="status-label"><span class="dot" style="background:'+color+'"></span>'+esc(label)+'</span><strong>'+esc(m.status||"Não verificado")+'</strong></div>';}).join("");
}
function renderProjects(){
  $("project-count").textContent=state.projects.length+" projeto(s) neste workspace";
  $("project-list").innerHTML=state.projects.length?state.projects.map(p=>'<article class="project-card"><h3>'+esc(projectLabel(p))+'</h3><p>'+esc(p.slug||"sem identificador")+'</p><p>'+esc(p.description||((p.paths||[]).join(" · ")||"Projeto compartilhado entre as áreas do NEXUS."))+'</p><div class="meta"><span class="pill '+(p.status==="active"?"good":"off")+'">'+esc(p.status||"ativo")+'</span><span class="pill off">'+esc(p.source==="aop"?"AOP sincronizado":"Workspace")+'</span></div><div class="actions" style="margin-top:12px"><button class="secondary" data-open-project="'+esc(p.slug)+'">Abrir projeto</button><button class="text-action" data-use-project="'+esc(p.slug)+'">Usar no planejador ↗</button></div></article>').join(""):'<div class="empty">Ainda não há projetos. Crie o primeiro acima; ele ficará disponível nas áreas do NEXUS que compartilham este workspace.</div>';
  $("project-list").querySelectorAll("button[data-open-project]").forEach(b=>b.onclick=()=>openProject(b.dataset.openProject));
  $("project-list").querySelectorAll("button[data-use-project]").forEach(b=>b.onclick=()=>useProject(b.dataset.useProject));
  $("project-detail").classList.add("hidden");
}
function useProject(slug){
  $("project").value=slug;
  setView("home");
  $("goal").focus();
}
async function openProject(slug){
  const detail=$("project-detail");
  detail.classList.remove("hidden");
  detail.innerHTML='<div class="empty">Carregando projeto…</div>';
  try{
    const data=await api("/api/projects/"+encodeURIComponent(slug));
    const p=data.project||{};
    const counts=Object.entries(data.counts||{}).map(([kind,count])=>[kind,count]);
    const labels={task:"Tarefas",conversation:"Conversas",decision:"Decisões",evidence:"Evidências",fact:"Informações",requirement:"Requisitos",approval:"Aprovações"};
    detail.innerHTML='<div class="card-title"><div><h3>'+esc(projectLabel(p))+'</h3><small>'+esc(p.slug||"")+' · '+esc(p.id||p.project_id||"Projeto AOP")+'</small></div><button class="secondary" id="close-project-detail" type="button">Fechar</button></div><p>'+esc(p.description||"Sem descrição cadastrada.")+'</p><div class="stat-grid">'+(counts.length?counts.map(([kind,count])=>'<div class="stat"><b>'+count+'</b><span>'+esc(labels[kind]||kind)+'</span></div>').join(""):'<div class="empty">Nenhum registro associado a este projeto ainda.</div>')+'</div><div class="divider"></div><div class="card-title"><h3>Atividade recente</h3><small>'+data.total_items+' registro(s)</small></div><div class="entity-list">'+(data.items||[]).map(item=>'<article class="entity"><strong>'+esc(item.title)+'</strong><small>'+esc(item.id)+' · '+esc(labels[item.kind]||item.kind)+' · '+esc(item.status)+'</small></article>').join("")+'</div><div class="actions" style="margin-top:15px"><button class="primary" id="project-detail-plan" type="button">Planejar neste projeto ↗</button></div>';
    $("close-project-detail").onclick=()=>detail.classList.add("hidden");
    $("project-detail-plan").onclick=()=>useProject(p.slug);
  }catch(error){detail.innerHTML='<div class="error-box">'+esc(error.message)+'</div>';}
}
async function createProject(event){
  event.preventDefault();
  const name=$("new-project-name").value.trim();
  const description=$("new-project-description").value.trim();
  const path=$("new-project-path").value.trim();
  const button=$("create-project-button"),message=$("create-project-message");
  button.disabled=true;message.textContent="Criando registro central do projeto…";
  try{
    const created=await postApi("/api/projects",{name,description,path});
    $("create-project-form").reset();
    await refreshAll();
    renderProjects();
    message.textContent="Projeto "+projectLabel(created)+" criado e disponível nas áreas compartilhadas do NEXUS.";
    await openProject(created.slug);
  }catch(error){message.textContent=error.message;}
  finally{button.disabled=false;}
}
function renderSettings(){
  const s=state.status||{};const rows=[["Execução","Local (loopback)"],["Workspace","Dados locais do projeto"],["Modelos no catálogo",s.model_count??0],["Modelos recomendáveis",s.recommendable_count??0],["Skills cadastradas",s.skill_count??0],["Histórico de aprendizado",s.learning_backend||"Não verificado"],["Envio externo",s.api_configured?"API configurada; confirmação humana":"Aguardando API BYOK"],["Versão do catálogo",s.catalog_schema??"não informada"]];
  for(const p of (s.providers||[])){const status=p.available?(p.mode==="manual"?"Fallback manual":"Disponível"):(p.state||p.reason||"Indisponível");rows.push(["Provedor: "+p.name,status]);}
  $("settings-list").innerHTML=rows.map(x=>'<div class="status-row"><span>'+esc(x[0])+'</span><strong>'+esc(x[1])+'</strong></div>').join("");
  renderGuide();
}
function renderGuide(){
  const s=state.status||{};
  const modules=Array.isArray(s.modules)?s.modules:[];
  const groups=new Map();
  for(const m of modules){
    const phase=m.phase||"Outros módulos";
    if(!groups.has(phase))groups.set(phase,[]);
    groups.get(phase).push(m);
  }
  $("agent-list").innerHTML=groups.size?Array.from(groups.entries()).map(([phase,items])=>
    '<section class="guide-phase"><h4>'+esc(phase)+'</h4>'+items.map(m=>
      '<article class="guide-module"><div class="guide-module-head"><strong>'+esc(m.name||"Módulo")+'</strong><span class="pill '+esc(m.tone||"off")+'">'+esc(m.status||"Não verificado")+'</span></div><p>'+esc(m.detail||"Sem descrição registrada.")+'</p></article>'
    ).join("")+'</section>'
  ).join(""):'<div class="empty">O runtime não retornou módulos nesta consulta.</div>';

  const integrity=s.integrity_ok===true?"Íntegro":s.integrity_ok===false?"Requer atenção":"Não verificado";
  $("integrity").textContent=integrity;
  $("approval-count").textContent=String(state.approvals.length);
  const available=(s.providers||[]).filter(p=>p.available).length;
  $("connector-count").textContent=String(available);
  $("approvals").innerHTML=state.approvals.length
    ?'<strong>'+state.approvals.length+' aprovação(ões) aguardando decisão.</strong>'
    :'Nenhuma aprovação pendente no momento.';
  const pending=modules.filter(m=>m.tone!=="good");
  $("issue-count").textContent=String(pending.length)+" pendente(s)";
  $("issues").innerHTML=pending.length
    ?pending.slice(0,6).map(m=>'<div class="guide-pending-item"><strong>'+esc(m.name||"Módulo")+'</strong><span>'+esc(m.status||"Pendente")+'</span></div>').join("")+(pending.length>6?'<p>+'+(pending.length-6)+' outros módulos no catálogo local.</p>':'')
    :'Nenhuma capacidade pendente foi sinalizada pelo runtime.';
}
const INTEGRATION_STATE_LABEL={healthy:"Funcionando",connected:"Conectada",pending_authorization:"Aguardando autorização",credential_expired:"Credencial expirada",incomplete_configuration:"Configuração incompleta",error:"Com erro",disconnected:"Desconectada"};
const INTEGRATION_STATE_TONE={healthy:"good",connected:"good",pending_authorization:"warn",credential_expired:"warn",incomplete_configuration:"warn",error:"",disconnected:"off"};
const INTEGRATION_CONFIG_FIELDS=[["base_url","URL base da API"],["default_model","Modelo padrão"],["export_path","Arquivo de exportação (JSON/ZIP)"],["root","Diretório de armazenamento"],["api_version","Versão da API"],["max_tokens","Máximo de tokens"],["oauth_client_id","Client ID OAuth"],["timeout_seconds","Timeout (segundos)"],["max_results","Máximo de resultados"],["max_calls_per_day","Chamadas por dia"],["monthly_budget","Orçamento mensal (USD)"]];
function integrationTone(s){return INTEGRATION_STATE_TONE[s]||"off";}
function integrationLabel(s){return INTEGRATION_STATE_LABEL[s]||s;}
async function loadIntegrations(){
  $("integration-list").innerHTML='<div class="empty">Consultando a Central de Integrações…</div>';
  try{
    const data=await api("/api/integrations");
    state.integrations=data.integrations||[];
    renderVaultBanner(data);renderIntegrations();
  }catch(e){$("integration-list").innerHTML='<div class="error-box">'+esc(e.message)+'</div>';}
}
function renderVaultBanner(data){
  const v=data.vault||{};const counts=data.counts||{};
  const keySource=v.key_source?("chave mestra via "+(v.key_source==="environment"?"variável de ambiente":v.key_source==="keyfile"?"arquivo 0600":"arquivo gerado")):"chave mestra indisponível";
  $("vault-banner").innerHTML='<div class="card-title"><h3>Cofre de credenciais</h3><span class="pill '+(v.available?"good":"warn")+'">'+(v.available?"CRIPTOGRAFADO EM REPOUSO":"INDISPONÍVEL")+'</span></div>'
    +'<div class="status-list">'
    +'<div class="status-row"><span>Estado</span><strong>'+(v.available?"Fernet ativo; segredos cifrados fora do banco":"Sem cofre: nenhuma credencial será gravada")+'</strong></div>'
    +'<div class="status-row"><span>Origem da chave mestra</span><strong>'+esc(keySource)+'</strong></div>'
    +'<div class="status-row"><span>Integrações</span><strong>'+esc(String(counts.total??0))+' declaradas · '+esc(String(counts.configured??0))+' configuradas · '+esc(String(counts.healthy??0))+' funcionando</strong></div>'
    +'</div>'
    +(v.available?"":'<div class="warning-box" style="margin-top:12px">Defina <code>NEXUS_VAULT_KEY</code> (32 bytes em hex ou chave Fernet) para gravar credenciais. Sem ela a Central recusa em vez de armazenar em texto puro.</div>');
  $("integration-count").textContent=(counts.total??0)+" integração(ões) declaradas neste workspace";
}
function renderIntegrations(){
  const items=state.integrations||[];
  $("integration-list").innerHTML=items.length?items.map(item=>{
    const tone=integrationTone(item.state);
    const caps=(item.capabilities||[]).slice(0,4).map(c=>'<span class="pill">'+esc(c)+'</span>').join(" ");
    return '<article class="project-card" data-provider="'+esc(item.provider)+'">'
      +'<div class="result-top"><h3>'+esc(item.name)+'</h3><span class="pill '+tone+'">'+esc(item.state_label||integrationLabel(item.state))+'</span></div>'
      +'<p>'+esc(item.description||"")+'</p>'
      +'<p>'+esc(item.category||"")+' · '+esc(item.auth_method||"")+(item.authorized?" · autorizada":" · não autorizada")+'</p>'
      +'<div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px">'+caps+'</div>'
      +'<div class="status-list" style="margin-bottom:10px">'
      +'<div class="status-row"><span>Credencial</span><strong>'+(item.secret&&item.secret.configured?"gravada no cofre":"não gravada")+'</strong></div>'
      +'<div class="status-row"><span>Última verificação</span><strong>'+esc(item.last_check_at||"nunca")+'</strong></div>'
      +'</div>'
      +(item.last_error?'<div class="error-box" style="margin-bottom:10px">'+esc(item.last_error.message||"")+'</div>':'')
      +'<button class="secondary" type="button" data-open="'+esc(item.provider)+'">Configurar e testar</button>'
      +'</article>';
  }).join(""):'<div class="empty">Nenhuma integração declarada.</div>';
}
async function openIntegration(provider){
  const detail=$("integration-detail");
  detail.classList.remove("hidden");
  detail.innerHTML='<div class="empty">Carregando '+esc(provider)+'…</div>';
  try{
    const item=await api("/api/integrations/"+encodeURIComponent(provider));
    renderIntegrationDetail(item);
  }catch(e){detail.innerHTML='<div class="error-box">'+esc(e.message)+'</div>';}
}
function renderIntegrationDetail(item){
  const detail=$("integration-detail");
  const allowed=new Set([...(item.required_config||[]),...(item.optional_config||[]),"default_model","timeout_seconds","max_calls_per_day","max_results","monthly_budget","base_url","export_path","root","api_version","max_tokens","oauth_client_id"]);
  const fields=INTEGRATION_CONFIG_FIELDS.filter(f=>allowed.has(f[0]));
  const config=item.config||{};
  const usage=item.usage||{};
  const grants=item.grants||{};
  const history=(item.history||[]).slice().reverse();
  detail.innerHTML='<div class="card-title"><h3>'+esc(item.name)+'</h3><span class="pill '+integrationTone(item.state)+'">'+esc(item.state_label||integrationLabel(item.state))+'</span></div>'
    +'<div class="status-list">'
    +'<div class="status-row"><span>Provedor</span><strong>'+esc(item.provider)+'</strong></div>'
    +'<div class="status-row"><span>Categoria</span><strong>'+esc(item.category)+'</strong></div>'
    +'<div class="status-row"><span>Método de autenticação</span><strong>'+esc(item.auth_method)+'</strong></div>'
    +'<div class="status-row"><span>Permissões concedidas</span><strong>'+esc((item.permissions||[]).join(", ")||"—")+'</strong></div>'
    +'<div class="status-row"><span>Capacidades</span><strong>'+esc((item.capabilities||[]).join(", "))+'</strong></div>'
    +'<div class="status-row"><span>Operações de leitura</span><strong>'+esc((item.read_operations||[]).join(", "))+'</strong></div>'
    +'<div class="status-row"><span>Operações de escrita</span><strong>'+esc((item.write_operations||[]).join(", ")||"—")+'</strong></div>'
    +'<div class="status-row"><span>Autorizada</span><strong>'+(item.authorized?"sim":"não")+'</strong></div>'
    +'<div class="status-row"><span>Última verificação</span><strong>'+esc(item.last_check_at||"nunca")+'</strong></div>'
    +'<div class="status-row"><span>Credencial</span><strong>'+(item.secret&&item.secret.configured?esc(item.secret.masked)+" · cofre "+esc(item.secret.vault_key_source||"?" ):"não gravada")+'</strong></div>'
    +'<div class="status-row"><span>Uso</span><strong>'+esc(String(usage.calls||0))+' chamadas · '+esc(String(usage.reads||0))+' leituras · '+esc(String(usage.writes||0))+' escritas · '+esc(String(usage.failures||0))+' falhas</strong></div>'
    +'<div class="status-row"><span>Limites</span><strong>'+(item.limits&&item.limits.max_calls_per_day?esc(item.limits.max_calls_per_day)+" chamadas/dia":"sem limite diário")+(item.limits&&item.limits.monthly_budget?" · USD "+esc(item.limits.monthly_budget)+"/mês":"")+'</strong></div>'
    +'</div>'
    +(item.last_error?'<div class="error-box" style="margin-top:12px"><strong>'+esc(item.last_error.error_type||"erro")+'</strong> · '+esc(item.last_error.message||"")+'<br><small>em '+esc(item.last_error.at||"")+'</small></div>':'')
    +'<div class="divider"></div>'
    +'<div class="field"><label>Credencial / API key</label><input type="password" id="int-secret" autocomplete="off" placeholder="'+((item.secret&&item.secret.configured)?"Deixe em branco para manter a credencial atual":"Cole a credencial")+'"></div>'
    +'<div class="form-grid" id="int-config">'+fields.map(f=>'<div class="field"><label for="int-'+esc(f[0])+'">'+esc(f[1])+'</label><input id="int-'+esc(f[0])+'" data-config="'+esc(f[0])+'" value="'+esc(config[f[0]]!==undefined&&config[f[0]]!==null?config[f[0]]:"")+'" placeholder="'+esc((item.required_config||[]).includes(f[0])?"obrigatório":"")+'"></div>').join("")+'</div>'
    +'<div class="divider"></div>'
    +'<div class="form-grid"><div class="field"><label for="int-projects">Projetos autorizados (vazio = todos)</label><input id="int-projects" value="'+esc((grants.projects||[]).join(", "))+'" placeholder="slug-do-projeto, outro-projeto"></div>'
    +'<div class="field"><label for="int-agents">Agentes autorizados</label><input id="int-agents" value="'+esc((grants.agents||[]).join(", "))+'" placeholder="executor, reviewer"></div></div>'
    +'<div class="actions">'
    +'<button class="primary" type="button" data-action="configure">Salvar configuração</button>'
    +'<button class="secondary" type="button" data-action="authorize">Autorizar</button>'
    +'<button class="secondary" type="button" data-action="test">Testar conexão</button>'
    +'<button class="secondary" type="button" data-action="grant">Definir acessos</button>'
    +'<button class="secondary" type="button" data-action="revoke">Revogar</button>'
    +'</div>'
    +'<div class="note" id="int-message" role="status">Nenhuma alteração aplicada ainda.</div>'
    +'<div class="divider"></div>'
    +'<h4 style="font-size:11px;margin:0 0 8px">Histórico de utilização</h4>'
    +'<div class="entity-list">'+(history.length?history.map(h=>{const d=h.detail||{};return '<div class="status-row"><span>'+esc((h.timestamp||"").replace("T"," ").slice(0,19))+' · '+esc(h.operation||h.event||"")+(d.write?" (escrita)":"")+'</span><strong>'+(h.ok?"ok":"falha")+(d.error_type?" · "+esc(d.error_type):"")+(d.duration_ms!==undefined?" · "+esc(d.duration_ms)+"ms":"")+'</strong></div>';}).join(""):'<div class="empty">Sem registros ainda.</div>')+'</div>';
  detail.querySelectorAll("[data-action]").forEach(button=>button.addEventListener("click",()=>integrationAction(item.provider,button.dataset.action,detail)));
  detail.scrollIntoView({behavior:matchMedia("(prefers-reduced-motion: reduce)").matches?"auto":"smooth",block:"nearest"});
}
function collectIntegrationConfig(detail){
  const config={};
  detail.querySelectorAll("[data-config]").forEach(input=>{
    const value=String(input.value||"").trim();
    if(value!=="")config[input.dataset.config]=value;
  });
  return config;
}
async function integrationAction(provider,action,detail){
  const message=detail.querySelector("#int-message");
  const set=(text,tone)=>{if(message){message.textContent=text;message.className="note";}};
  try{
    let payload={};
    if(action==="configure"){
      const secret=(detail.querySelector("#int-secret")||{}).value||"";
      payload={config:collectIntegrationConfig(detail)};
      if(String(secret).trim())payload.secret=String(secret).trim();
      if(!Object.keys(payload.config).length&&!payload.secret){set("Nada para salvar: preencha ao menos um campo.");return;}
    }
    if(action==="revoke"){
      if(!window.confirm("Revogar a autorização e apagar a credencial cifrada desta integração?")){set("Revogação cancelada.");return;}
      payload={forget:true};
    }
    if(action==="grant"){
      const split=id=>String((detail.querySelector(id)||{}).value||"").split(",").map(v=>v.trim()).filter(Boolean);
      payload={projects:split("#int-projects"),agents:split("#int-agents")};
    }
    set("Executando "+action+"…");
    const result=await postApi("/api/integrations/"+encodeURIComponent(provider)+"/"+action,payload);
    const refreshed=await api("/api/integrations/"+encodeURIComponent(provider));
    renderIntegrationDetail(refreshed);
    renderIntegrations();
    const ok=result&&result.state?integrationLabel(result.state):action;
    const box=document.querySelector("#int-message");
    if(box)box.textContent="Concluído. Estado atual: "+ok+".";
  }catch(e){
    const box=document.querySelector("#int-message");
    if(box){box.textContent="Falha: "+e.message;box.className="note";box.style.color="#ed8d9a";}
  }
}
async function runIntegrationPlan(){
  const objective=String($("integration-objective").value||"").trim();
  const box=$("integration-plan-result");
  if(!objective){box.innerHTML='<div class="error-box">Descreva o objetivo.</div>';return;}
  box.innerHTML='<div class="empty">Selecionando integrações…</div>';
  try{
    const plan=await postApi("/api/integrations/plan",{objective:objective,project:$("project").value||null});
    const rows=(plan.steps||[]).map(step=>'<div class="result-item"><small>Etapa '+esc(step.step)+' · '+esc(step.capability)+'</small><strong>'+esc(step.action)+'</strong>'+(step.reason?'<p style="margin-top:6px;color:#ed8d9a;font-size:11px">'+esc(step.reason)+'</p>':'<p style="margin-top:6px;color:#8de0bc;font-size:11px">pronta</p>')+'</div>').join("");
    box.innerHTML='<div class="divider"></div><div class="result-top"><h3 style="margin:0;font-size:13px">Plano automático</h3><span class="pill '+(plan.blocked?"warn":"good")+'">'+esc(plan.ready)+" pronta(s) · "+esc(plan.blocked)+' bloqueada(s)</span></div>'
      +'<div class="result-grid">'+rows+'</div>'
      +'<div class="note">Integrações selecionadas: '+esc((plan.integrations_ready||[]).join(", ")||"nenhuma")+'.</div>';
  }catch(e){box.innerHTML='<div class="error-box">'+esc(e.message)+'</div>';}
}
function renderPlan(d){
  const t=$("plan-result");t.classList.remove("hidden");const model=d.modelo||{},objective=d.objetivo||{},consumption=d.consumo||{},planner=d.planner||{};
  const unknowns=(d.desconhecido||[]).map(x=>x.item+": "+x.motivo);const steps=(planner.etapas||d.estrategia?.etapas||[]).map(x=>typeof x==="string"?x:JSON.stringify(x));const criteria=(d.criterios_qualidade||[]).map(x=>x.descricao||x);const skills=(d.skills?.selecionadas||[]).map(x=>x.nome+" ("+x.versao+")");
  let html='<div class="divider"></div><div class="result-top"><h3 style="margin:0;font-size:13px">Resultado do planejamento</h3><span class="pill '+(d.pronto?"good":"warn")+'">'+(d.pronto?"Pronto para decisão":"Aguardando dependências")+'</span></div>';
  html+='<div class="result-grid"><div class="result-item"><small>Complexidade</small><strong>'+esc(objective.complexidade||"Não identificada")+'</strong></div><div class="result-item"><small>Domínio</small><strong>'+esc(d.dominio||"Indefinido")+'</strong></div><div class="result-item"><small>Modelo recomendado</small><strong>'+esc(model.escolhido||"Nenhum modelo validado")+'</strong></div><div class="result-item"><small>Contexto estimado</small><strong>'+esc(consumption.entrada_total_estimada??consumption.tokens_depois??"—")+' tokens</strong></div></div>';
  html+='<div class="result-block"><h4>Estratégia</h4><p>'+esc(planner.estrategia||d.estrategia?.nome||model.motivo||"Sem recomendação disponível")+'</p></div>';
  html+='<div class="result-block"><h4>Etapas propostas</h4>'+(steps.length?'<ul>'+steps.map(x=>'<li>'+esc(x)+'</li>').join("")+'</ul>':'<p>Nenhuma etapa foi gerada.</p>')+'</div>';
  html+='<div class="result-block"><h4>Skills selecionadas</h4><p>'+(skills.length?skills.map(esc).join(" · "):"Nenhuma skill qualificada selecionada.")+'</p></div>';
  html+='<div class="result-block"><h4>Critérios de qualidade</h4>'+(criteria.length?'<ul>'+criteria.map(x=>'<li>'+esc(x)+'</li>').join("")+'</ul>':'<p>Sem critérios identificados.</p>')+'</div>';
  if(unknowns.length)html+='<div class="result-block"><h4>Dependências e incertezas</h4><ul>'+unknowns.map(x=>'<li>'+esc(x)+'</li>').join("")+'</ul></div>';
  html+='<div class="warning-box" style="margin-top:10px">'+esc(d.envio?.motivo||"O planejamento não enviou dados a provedores.")+'</div>';t.innerHTML=html;
}
function renderPrepared(prepared){
  const t=$("plan-result");
  const manual=prepared.mode==="manual";
  const intro=manual
    ?'<p>Pacote congelado por 24 horas. Copie estes bytes para o assistente que preferir, sem editar, e cole a resposta abaixo. Nada sai da máquina pelo NEXUS.</p>'
    :'<p>Pacote congelado por 20 minutos. O Gateway enviará estes mesmos bytes, sem recompilar o contexto.</p>';
  const manualForm=manual
    ?'<div class="actions"><button class="secondary" id="manual-copy" type="button">Copiar conteúdo</button><span class="note" id="manual-copy-state" aria-live="polite"></span></div>'
      +'<div class="field"><label for="manual-response">Resposta recebida</label><textarea id="manual-response" placeholder="Cole aqui a resposta completa do assistente."></textarea></div>'
      +'<div class="field"><label for="manual-model">Modelo usado (opcional)</label><input id="manual-model" maxlength="128" placeholder="Deixe vazio se não souber: fica registrado como desconhecido."></div>'
      +'<div class="actions"><button class="primary" id="manual-record" type="button" disabled>Registrar resposta</button></div>'
      +'<p class="note">A resposta entra no histórico como dado não confiável, ligada a este pacote. Custo e uso ficam como desconhecidos.</p>'
    :'';
  t.innerHTML+='<section class="result-block prepared-review"><div class="result-top"><h4>'+(manual?"Conteúdo exato para copiar":"Conteúdo exato que será enviado")+'</h4><span class="pill warn">Aguardando sua revisão</span></div>'+intro+'<details open><summary>Visualizar contexto completo</summary><pre class="prompt-preview">'+esc(prepared.prompt)+'</pre></details><div class="result-item"><small>SHA-256 do conteúdo</small><strong>'+esc(prepared.digest)+'</strong></div><label class="review-check"><input id="context-reviewed" type="checkbox"> Li e revisei o conteúdo exato acima.</label>'+manualForm+'</section>';
  $("context-reviewed").addEventListener("change",event=>{state.reviewed=event.target.checked;updateSendButton();});
  if(manual){
    $("manual-response").addEventListener("input",updateSendButton);
    $("manual-copy").addEventListener("click",copyPreparedPrompt);
    $("manual-record").addEventListener("click",recordManualResponse);
  }
  updateSendButton();
}
function renderProviders(){
  const providers=state.status?.providers||[];
  const available=providers.filter(p=>AUTO_PROVIDERS.includes(p.name)&&p.available);
  const manual=providers.find(p=>p.name==="manual"&&p.available);
  const select=$("provider-select");const previous=select.value;
  const labels={anthropic:"Claude · Anthropic API",claude_code:"Claude · assinatura Pro/Max",openai:"OpenAI · Responses API"};
  select.innerHTML=available.map(p=>'<option value="'+esc(p.name)+'">'+labels[p.name]+'</option>').join("")
    +(manual?'<option value="manual">Manual · copiar e colar</option>':'')
    ||'<option value="">Nenhum conector autenticado</option>';
  if(available.some(p=>p.name===previous))select.value=previous;
  updateSendButton();
  $("provider-select").onchange=()=>{invalidatePrepared();renderProviders();};
  $("send-note").textContent=select.value==="manual"
    ?"Modo manual: o NEXUS congela o conteúdo para você copiar a outro assistente e registra a resposta colada. Nada é enviado automaticamente."
    :available.length
    ?(select.value==="claude_code"?"O envio usa o Claude Code oficial autenticado na sua assinatura. Consome os limites do plano; não usa API key. Ferramentas locais ficam desativadas neste conector.":"O envio transmite o contexto do projeto e sua mensagem à API selecionada. Pode gerar cobrança na conta de API.")
    :"Nenhum conector autenticado. Para usar sua assinatura, autentique o Claude Code com claude auth login. APIs BYOK continuam disponíveis separadamente.";
}
function renderSendResult(data){
  const execution=data.execution||{};
  const response=execution.response||execution.partial||"O provedor não retornou texto.";
  const status=execution.status||data.turn?.status||"—";
  $("send-result").classList.remove("hidden");
  $("send-result").innerHTML='<div class="result-top"><strong>'+esc(execution.model||"Modelo não informado")+'</strong><span class="pill '+(status==="completed"?"good":"warn")+'">'+esc(status)+'</span></div>'
    +'<div class="result-grid"><div class="result-item"><small>Turno</small><strong>'+esc(data.turn?.index??"—")+'</strong></div><div class="result-item"><small>Histórico reenviado</small><strong>'+((data.turn?.history_resent)?"Sim":"Não")+'</strong></div><div class="result-item"><small>Tokens medidos</small><strong>'+esc(execution.tokens_actual??"não informado")+'</strong></div><div class="result-item"><small>Custo</small><strong>'+esc(execution.cost||"desconhecido")+'</strong></div></div>'
    +'<div class="result-block"><h4>Resposta do provedor</h4><p style="white-space:pre-wrap;overflow-wrap:anywhere">'+esc(response)+'</p></div>';
}
async function sendTurn(){
  const provider=$("provider-select").value,message=$("send-message").value.trim()||$("goal").value.trim(),max=Number($("tokens").value||6000);
  if(!state.prepared||!state.reviewed){alert("Faça o planejamento e revise o conteúdo exato antes de enviar.");return;}
  if(!provider||!state.conversation_id){alert("Provedor ou conversa não disponíveis. Planeje novamente.");return;}
  if(!window.confirm("Enviar o pacote revisado para "+provider+"\nSHA-256: "+state.prepared.digest+"\nO conteúdo não será recompilado. O envio pode gerar cobrança ou consumir limites do plano."))return;
  const button=$("send");button.disabled=true;button.textContent="Enviando…";
  try{
    const path="/api/conversations/"+encodeURIComponent(state.conversation_id)+"/turn";
    const result=await postApi(path,{provider:provider,message:message,max_tokens:max,prepared_id:state.prepared.id});
    state.conversation_id=result.conversation.id;
    $("conversation-state").textContent="Conversa ativa · "+result.conversation.id;
    $("new-conversation").disabled=false;
    renderSendResult(result);
    $("send-message").value="";
    state.prepared=null;state.reviewed=false;clearPreparedPreview();updateSendButton();
    loadConversations();refreshConversationHistory();
  }catch(error){
    $("send-result").classList.remove("hidden");
    $("send-result").innerHTML='<div class="error-box">'+esc(error.message)+'<br>O pacote atual não será reutilizado. Verifique o histórico antes de tentar outro envio.</div>';
    state.prepared=null;state.reviewed=false;clearPreparedPreview();updateSendButton();
    loadConversations();refreshConversationHistory();
  }finally{
    button.textContent="Enviar com confirmação ↗";
    updateSendButton();
  }
}
async function copyPreparedPrompt(){
  if(!state.prepared)return;
  const note=$("manual-copy-state");
  try{await navigator.clipboard.writeText(state.prepared.prompt);note.textContent="Copiado. Cole sem editar.";}
  catch(e){const pre=$("plan-result").querySelector(".prompt-preview");const range=document.createRange();range.selectNodeContents(pre);const sel=window.getSelection();sel.removeAllRanges();sel.addRange(range);note.textContent="A área de transferência não está disponível. O conteúdo foi selecionado: use Ctrl+C.";}
}
async function recordManualResponse(){
  if(!state.prepared||!state.reviewed||state.prepared.mode!=="manual")return;
  const response=$("manual-response").value,model=$("manual-model").value.trim();
  const message=$("send-message").value.trim()||$("goal").value.trim(),max=Number($("tokens").value||6000);
  const button=$("manual-record");button.disabled=true;button.textContent="Registrando…";
  try{
    const path="/api/conversations/"+encodeURIComponent(state.conversation_id)+"/manual-response";
    const result=await postApi(path,{prepared_id:state.prepared.id,message:message,max_tokens:max,response:response,model:model});
    state.conversation_id=result.conversation.id;
    $("conversation-state").textContent="Conversa ativa · "+result.conversation.id;
    $("new-conversation").disabled=false;
    renderSendResult(result);
    $("send-message").value="";
    state.prepared=null;state.reviewed=false;clearPreparedPreview();updateSendButton();
    loadConversations();refreshConversationHistory();
  }catch(error){
    $("send-result").classList.remove("hidden");
    $("send-result").innerHTML='<div class="error-box">'+esc(error.message)+'</div>';
    button.textContent="Registrar resposta";updateSendButton();
  }
}
function newConversation(){
  state.conversation_id=null;state.prepared=null;state.reviewed=false;state.plan=null;
  $("conversation-state").textContent="Nova conversa";
  $("new-conversation").disabled=true;
  $("send-result").classList.add("hidden");
  $("plan-result").classList.add("hidden");
  $("conversation-history").classList.add("hidden");$("conversation-history").innerHTML="";
  renderConversationList();
  updateSendButton();
}
const CONVERSATION_STATUS={open:["Aberta","good"],sending:["Envio em andamento ou interrompido","warn"]};
const TURN_STATUS={sent:"enviado",answered:"respondido",failed:"falhou"};
const EXECUTION_STATUS={completed:"concluída",incomplete:"incompleta",running:"em execução"};
function fmtDate(v){const d=new Date(v);return v&&!isNaN(d)?d.toLocaleString("pt-BR"):"data não registrada";}
function releaseHint(id){return 'Envio em andamento ou interrompido. Aguarde alguns minutos; se nenhum envio estiver em curso, confira no provedor se a chamada chegou e libere no terminal com <code>python -m agent release-conversation --id '+esc(id)+' --body "o que foi conferido"</code>. Depois use “Atualizar lista”.';}
let conversationsSeq=0;
async function loadConversations(){
  const project=$("project").value,box=$("conversation-list"),seq=++conversationsSeq;
  if(!project){state.conversations=[];box.innerHTML='<p>Escolha um projeto para ver as conversas registradas.</p>';return;}
  box.setAttribute("aria-busy","true");box.innerHTML='<p>Carregando conversas…</p>';
  try{
    const d=await api("/api/conversations?"+new URLSearchParams({project:project,limit:"20"}).toString());
    if(seq!==conversationsSeq)return;
    state.conversations=Array.isArray(d.conversations)?d.conversations:[];
    renderConversationList();
  }catch(e){
    if(seq!==conversationsSeq)return;
    state.conversations=[];
    box.innerHTML='<div class="error-box">Não foi possível carregar as conversas: '+esc(e.message)+'. Use “Atualizar lista” para tentar de novo.</div>';
  }finally{if(seq===conversationsSeq)box.setAttribute("aria-busy","false");}
}
function renderConversationList(){
  const box=$("conversation-list"),items=state.conversations||[];
  if(!$("project").value){box.innerHTML='<p>Escolha um projeto para ver as conversas registradas.</p>';return;}
  if(!items.length){box.innerHTML='<p>Nenhuma conversa registrada para este projeto. Ao planejar com um provedor selecionado, a conversa aparece aqui.</p>';return;}
  box.innerHTML='<div class="entity-list">'+items.map(c=>{
    const st=CONVERSATION_STATUS[c.status]||[c.status||"estado desconhecido","off"];
    const goal=(c.goal||"Sem objetivo registrado")+(c.goal_truncated?"…":"");
    const last=c.last_turn?"último turno #"+c.last_turn.index+" "+(TURN_STATUS[c.last_turn.status]||c.last_turn.status)+" em "+fmtDate(c.last_turn.at):"nenhum turno enviado";
    let action;
    if(c.status==="sending")action='<p class="note">'+releaseHint(c.id)+'</p>';
    else if(c.id===state.conversation_id)action='<span class="pill good">Conversa atual</span>';
    else if(c.status==="open")action='<button class="secondary" type="button" data-resume="'+esc(c.id)+'" aria-label="Retomar a conversa '+esc(c.id)+': '+esc(goal.slice(0,80))+'">Retomar</button>';
    else action='<span class="note">Esta conversa não aceita novos turnos.</span>';
    const side=c.status==="sending"?'':action;
    return '<article class="entity"><div class="conversation-row"><div><strong>'+esc(goal)+'</strong><small>'+esc(c.id)+' · '+esc(c.turn_count)+' turno(s) · '+esc(last)+'</small><span class="pill '+st[1]+'">'+esc(st[0])+'</span></div>'+side+'</div>'+(c.status==="sending"?action:'')+'</article>';
  }).join("")+'</div>';
  box.querySelectorAll("button[data-resume]").forEach(b=>b.addEventListener("click",()=>resumeConversation(b.dataset.resume)));
}
function renderConversationHistory(c){
  const turns=c.turns||[];
  let html='<div class="result-top"><h4 id="conversation-history-title">Histórico da conversa '+esc(c.id)+'</h4><span class="pill good">Retomada</span></div>';
  html+='<p class="note">Objetivo: '+esc(c.goal)+(c.goal_truncated?"…":"")+'</p>';
  html+=turns.length?turns.map(t=>{
    const e=t.last_execution;
    let body='<p><strong>Mensagem:</strong> '+esc(t.message)+(t.message_truncated?"… (trecho de "+esc(t.message_chars)+" caracteres)":"")+'</p>';
    if(e){
      const resp=e.response||(e.error?"Sem resposta. Erro: "+e.error:"O provedor não retornou texto.");
      body+='<p><strong>Resposta</strong> · '+esc(e.provider||"provedor desconhecido")+' · '+esc(e.model||"desconhecido")+' · '+esc(EXECUTION_STATUS[e.status]||e.status)+':<br>'+esc(resp)+(e.response_truncated?"… (trecho de "+esc(e.response_chars)+" caracteres; o texto completo está no banco local)":"")+'</p>';
    }else body+='<p>Nenhuma execução registrada para este turno.</p>';
    return '<article class="result-block"><div class="result-top"><h4>Turno '+esc(t.index)+'</h4><span class="pill '+(t.status==="answered"?"good":"warn")+'">'+esc(TURN_STATUS[t.status]||t.status)+'</span></div>'+body+'</article>';
  }).join(""):'<p class="note">Nenhum turno enviado nesta conversa ainda.</p>';
  const next=$("provider-select").value
    ?'Escreva a próxima mensagem e use “Analisar e planejar”: o novo pacote usa esta conversa e reenvia o histórico necessário dentro do limite de tokens.'
    :'Nenhum provedor selecionado: sem provedor, “Analisar e planejar” só planeja localmente e não usa esta conversa.';
  html+='<p class="note">'+next+'</p>';
  $("conversation-history").innerHTML=html;
}
async function refreshConversationHistory(){
  const history=$("conversation-history"),id=state.conversation_id;
  if(history.classList.contains("hidden")||!id)return;
  try{const c=await api("/api/conversations/"+encodeURIComponent(id));if(c.id===state.conversation_id)renderConversationHistory(c);}
  catch(e){history.innerHTML='<div class="error-box">Não foi possível atualizar o histórico: '+esc(e.message)+'. Use “Atualizar lista” e retome de novo.</div>';}
}
async function resumeConversation(id){
  const history=$("conversation-history"),project=$("project").value;
  history.classList.remove("hidden");history.innerHTML='<p class="note" role="status">Carregando o histórico da conversa…</p>';
  try{
    const c=await api("/api/conversations/"+encodeURIComponent(id));
    if(c.project!==project)throw new Error("a conversa pertence a outro projeto; selecione o projeto dela antes de retomar");
    if(c.status!=="open"){
      history.innerHTML=c.status==="sending"?'<div class="warning-box">'+releaseHint(c.id)+'</div>':'<div class="warning-box">Esta conversa está em “'+esc(c.status)+'” e não aceita novos turnos.</div>';
      loadConversations();return;
    }
    state.prepared=null;state.reviewed=false;state.plan=null;clearPreparedPreview();
    state.conversation_id=c.id;
    $("conversation-state").textContent="Conversa retomada · "+c.id;
    $("new-conversation").disabled=false;
    $("plan-result").classList.add("hidden");$("send-result").classList.add("hidden");
    renderConversationHistory(c);renderConversationList();updateSendButton();
    history.focus();
  }catch(e){history.innerHTML='<div class="error-box">Não foi possível retomar a conversa: '+esc(e.message)+'. Use “Atualizar lista” e tente de novo.</div>';}
}
async function refreshAll(){
  const sync=$("sync-indicator"),refresh=$("refresh");
  sync.classList.add("hidden");sync.classList.remove("sync-finished");
  const reveal=setTimeout(()=>sync.classList.remove("hidden"),140);
  refresh.classList.add("is-loading");
  try{
    const values=await Promise.all([api("/api/projects"),api("/api/state"),api("/api/integrity"),api("/api/approvals"),api("/api/status")]);
    state.projects=Array.isArray(values[0])?values[0]:values[0].projects||[];state.entities=values[1].entities||[];state.metrics=values[1].metrics||[];state.integrity=values[2];state.approvals=Array.isArray(values[3])?values[3]:[];state.status=values[4];
    selectOptions();renderHome();renderProviders();loadConversations();if(state.view==="projects")renderProjects();if(state.view==="settings")renderSettings();
  }catch(e){
    $("system-status").innerHTML='<div class="error-box">'+esc(e.message)+'</div>';
    $("project-hint").textContent="Não foi possível atualizar o workspace: "+e.message;
  }finally{
    clearTimeout(reveal);refresh.classList.remove("is-loading");
    if(!sync.classList.contains("hidden")){sync.classList.add("sync-finished");setTimeout(()=>{sync.classList.add("hidden");sync.classList.remove("sync-finished");},240);}
  }
}
async function runPlan(){
  const project=$("project").value,goal=$("goal").value.trim(),message=$("send-message").value.trim()||goal,max=Number($("tokens").value||6000),strategy=$("strategy").value,provider=$("provider-select").value;
  if(!project){$("project-hint").textContent="Escolha ou registre um projeto antes de planejar.";return;}
  if(!goal||!message){$("goal").focus();return;}
  if(!Number.isInteger(max)||max<300||max>100000){alert("O limite deve ficar entre 300 e 100.000 tokens.");return;}
  const btn=$("plan"),result=$("plan-result");
  invalidatePrepared();btn.disabled=true;btn.innerHTML='Preparando <span aria-hidden="true">· · ·</span>';
  result.classList.remove("hidden");
  result.innerHTML='<div class="planning-state" role="status" aria-live="polite"><div class="agent-figure agent-working" aria-hidden="true"><span class="agent-aura"></span><span class="agent-orbit orbit-one"></span><span class="agent-orbit orbit-two"></span><svg viewBox="0 0 200 220"><path d="M100 28V47" fill="none" stroke="#c7a9ff" stroke-width="3" stroke-linecap="round"/><circle cx="100" cy="23" r="5" fill="#c7a9ff"/><rect x="54" y="47" width="92" height="80" rx="29" fill="#20192f" stroke="#b99bdf" stroke-width="2"/><ellipse cx="81" cy="84" rx="7" ry="9" fill="#c9aaff"/><ellipse cx="119" cy="84" rx="7" ry="9" fill="#c9aaff"/><path d="M88 105Q100 113 112 105" fill="none" stroke="#a989d7" stroke-width="2.5" stroke-linecap="round"/><rect x="70" y="132" width="60" height="53" rx="21" fill="#2a203d" stroke="#9275bd" stroke-width="2"/><rect x="88" y="145" width="24" height="17" rx="7" fill="#b795ed" fill-opacity=".32" stroke="#c9aaff" stroke-opacity=".8"/></svg></div><span>Planejando e congelando o conteúdo para sua revisão…</span></div>';
  try{
    if(provider){
      const prepared=await postApi("/api/prepare",{project:project,message:message,max_tokens:max,strategy:strategy,provider:provider,conversation_id:state.conversation_id});
      state.plan=prepared.plan;state.prepared=prepared.prepared;state.conversation_id=prepared.prepared.conversation;state.reviewed=false;
      renderPlan(prepared.plan);renderPrepared(prepared.prepared);
      $("conversation-state").textContent="Conversa preparada · "+state.conversation_id;
      $("new-conversation").disabled=false;
      loadConversations();
    }else{
      const query=new URLSearchParams({project:project,goal:message,max_tokens:String(max),strategy:strategy});
      const plan=await api("/api/plan?"+query.toString());
      state.plan=plan;state.prepared=null;state.reviewed=false;renderPlan(plan);
      result.innerHTML+='<div class="warning-box">Planejamento local concluído. Para revisar e enviar o conteúdo exato, conecte um provedor automático e execute o planejamento novamente.</div>';
      updateSendButton();
    }
  }catch(e){result.innerHTML='<div class="error-box">'+esc(e.message)+'</div>';state.prepared=null;state.reviewed=false;updateSendButton();}
  finally{btn.disabled=state.projects.length===0;btn.innerHTML='Analisar e planejar <span aria-hidden="true">↗</span>';}
}
async function searchMemory(){
  const q=$("memory-query").value.trim();if(!q)return;const project=$("memory-project").value;const p=new URLSearchParams({q:q,limit:"20"});if(project)p.set("project",project);$("memory-results").innerHTML='<div class="empty">Pesquisando na memória local…</div>';
  try{const hits=await api("/api/search?"+p.toString());$("memory-results").innerHTML=hits.length?hits.map(h=>'<article class="entity"><strong>'+esc(h.title||h.entity?.title||"Registro")+'</strong><small>'+esc(h.id||"")+' · '+esc(h.kind||"")+' · '+esc(h.score??"")+'</small><p>'+esc(h.body||h.snippet||"")+'</p></article>').join(""):'<div class="empty">Nenhum resultado para esta busca.</div>';}catch(e){$("memory-results").innerHTML='<div class="error-box">'+esc(e.message)+'</div>';}
}
document.querySelectorAll("#nav button[data-view]").forEach(b=>b.addEventListener("click",()=>setView(b.dataset.view)));
// Celular: Memória, Configurações e Integrações ficam no menu "Mais" (5 itens na barra inferior).
function setNavMore(open){const s=document.querySelector(".sidebar");if(!s)return;s.classList.toggle("more-open",open);$("nav-more").setAttribute("aria-expanded",String(open));if(open)$("nav-more-group").querySelector("button").focus();}
$("nav-more").addEventListener("click",ev=>{ev.stopPropagation();setNavMore(!document.querySelector(".sidebar").classList.contains("more-open"));});
document.addEventListener("click",ev=>{if(!ev.target.closest("#nav-more-group"))setNavMore(false);});
document.addEventListener("keydown",ev=>{if(ev.key==="Escape"&&document.querySelector(".sidebar.more-open")){setNavMore(false);$("nav-more").focus();}});
document.querySelectorAll("[data-prompt]").forEach(b=>b.addEventListener("click",()=>{$("goal").value=b.dataset.prompt;$("goal").focus();}));

$("refresh").addEventListener("click",refreshAll);$("create-project-form").addEventListener("submit",createProject);$("projects-refresh").addEventListener("click",async()=>{await refreshAll();renderProjects();});$("plan").addEventListener("click",runPlan);$("send").addEventListener("click",sendTurn);$("new-conversation").addEventListener("click",newConversation);$("clear").addEventListener("click",()=>{$("goal").value="";$("plan-result").classList.add("hidden");newConversation();});
$("memory-search").addEventListener("click",searchMemory);$("memory-query").addEventListener("keydown",e=>{if(e.key==="Enter")searchMemory();});
["goal","send-message","tokens"].forEach(id=>$(id).addEventListener("input",invalidatePrepared));
$("strategy").addEventListener("change",invalidatePrepared);
$("project").addEventListener("change",()=>{newConversation();invalidatePrepared();loadConversations();});
$("conversation-refresh").addEventListener("click",loadConversations);
$("integrations-refresh").addEventListener("click",loadIntegrations);
refreshAll();
</script>
</body></html>"""
HTML = with_fonts(HTML).replace("__NEXUS_VERSION__", __version__)


def handler(storage: Storage, vault: str | Path | None = None, provider_registry=None,
            csrf_token: str | None = None, allowed_providers=None, integration_owner=None,
            auth_service=None, public_origin: str | None = None):
    """Interface local; envio externo exige CSRF, origem local e acao humana.

    `integration_owner` é o dono das integrações: uma string fixa ou uma função
    que recebe o handler e devolve o identificador do usuário/organização. Sem
    identidade resolvida, o dono é `local` e o isolamento por escopo continua
    valendo para qualquer outro dono adicionado depois.

    `auth_service` (um `AuthService`) opcional resolve a identidade pela sessão
    do cookie: com ele ligado, as rotas de integrações/ferramentas passam a
    exigir sessão válida e gravam credenciais e uso por `org:user`, de modo que
    duas contas nunca leiam a credencial uma da outra.
    """

    from .gateway import default_registry
    if provider_registry is None:
        # Chaves BYOK do armazenamento protegido deste workspace, usadas só se a
        # variável de ambiente do provedor não existir. Nada é ativado sem *_MODEL.
        from .credentials import CredentialStore
        provider_registry = default_registry(credential_store=CredentialStore(storage.data_dir / "credentials"))
    registry = provider_registry
    token = csrf_token or secrets.token_urlsafe(32)
    # Atrás de um proxy reverso NO MESMO HOST (Caddy/nginx com TLS), o navegador manda o
    # Host e a Origin públicos. Só esse endereço, declarado por quem opera, entra na lista;
    # a conexão continua tendo de vir do loopback.
    public = urllib.parse.urlsplit(public_origin) if public_origin else None
    import os
    access_log_json = os.environ.get("NEXUS_ACCESS_LOG", "").lower() == "json"

    def allowed_sets(port: int) -> tuple[set[str], set[str]]:
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        if public is not None:
            hosts.add(public.netloc)
            origins.add(f"{public.scheme}://{public.netloc}")
        return hosts, origins
    # "manual" não envia nada: congela o pacote para o usuário copiar e registra a resposta colada.
    allowed = {"anthropic", "openai", "claude_code", "manual"} if allowed_providers is None else set(allowed_providers)

    def integration_owner_for(request_handler) -> str | None:
        """Dono das integrações; `None` significa 'sem sessão válida'."""
        if auth_service is not None:
            try:
                principal = auth_service.authenticate_handler(request_handler)
            except Exception:
                principal = None
            if principal is None:
                return None
            return f"{principal.org_id}:{principal.user_id}"
        resolver = integration_owner
        if callable(resolver):
            try:
                return str(resolver(request_handler) or "local")
            except Exception:
                return "local"
        return str(resolver or "local")

    class DashboardHandler(BaseHTTPRequestHandler):
        def end_headers(self) -> None:
            # Em toda resposta: outro site não pode abrir o painel numa moldura escondida e fazer
            # a pessoa clicar nele, nem carregar o que ele serve.
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            super().end_headers()

        def _send(self, body: bytes, content_type: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, value, status: int = 200) -> None:
            self._send(json.dumps(value, ensure_ascii=False, default=str).encode(), "application/json; charset=utf-8", status)

        def _base_url(self) -> str:
            if public is not None:
                return f"{public.scheme}://{public.netloc}"
            return f"http://127.0.0.1:{self.server.server_port}"

        def _redirect(self, location: str) -> None:
            self.send_response(303)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def _principal(self):
            """Sessão do cookie, ou None. Sem AuthService ligado não há sessão a checar."""
            if auth_service is None:
                return None
            try:
                return auth_service.authenticate_handler(self)
            except Exception:
                return None

        def _admit(self, principal, path: str = "") -> bool:
            """Modelo silo: só a organização dona da instância entra nos dados.

            Registra o ator da requisição para a trilha de auditoria. Devolve False
            (já respondido 403) para sessão válida de outra organização.
            """
            from .request_context import set_actor
            # Integrações e ferramentas já isolam por `org:user` no próprio armazenamento;
            # o resto do workspace (projetos, memória, conversas) é da organização da instância.
            isolada_por_dono = path.startswith("/api/integrations")
            if not isolada_por_dono and auth_service.instance_org_id() != principal.org_id:
                self._json({"error": "Esta instância pertence a outra organização; "
                                     "sua conta não tem acesso a estes dados."}, 403)
                return False
            set_actor({"user_id": principal.user_id, "org_id": principal.org_id,
                       "roles": sorted(principal.roles)})
            return True

        def _health(self) -> None:
            estado = storage.health()
            self._json({"status": "ok" if estado == "ok" else "degraded", "database": estado,
                        "auth": "enabled" if auth_service is not None else "disabled"},
                       200 if estado == "ok" else 503)

        def _page(self, page: str, principal) -> bytes:
            page = page.replace("__NEXUS_CSRF_TOKEN__", token)
            if principal is not None:
                from .login_page import inject_session_bar
                page = inject_session_bar(page, email=principal.email, roles=principal.roles,
                                          csrf_token=token, auth_csrf=principal.csrf_token)
            return page.encode("utf-8")

        def _auth_dispatch(self, method: str, path: str, payload) -> None:
            """Encaminha /api/auth/* para o AuthService sem tocar no socket.

            O painel já validou `X-Nexus-CSRF` (token da página). O AuthService
            valida o CSRF da própria sessão, que é outro valor: vem em
            `X-Nexus-Auth-CSRF` para não colidir com o token do painel.
            """
            try:
                response = auth_service.dispatch(
                    method, path, payload,
                    cookie=self.headers.get("Cookie"),
                    csrf_token=(self.headers.get("X-Nexus-Auth-CSRF")
                                or self.headers.get("X-Nexus-CSRF")),
                    ip=self.client_address[0] if self.client_address else None,
                    user_agent=self.headers.get("User-Agent"),
                )
            except Exception:
                self._json({"error": "Falha interna de autenticação."}, 500)
                return
            body = auth_service.response_json(response)
            self.send_response(response.status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for key, value in (response.headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            from .request_context import set_actor
            set_actor(None)
            # Anti DNS rebinding: uma página externa pode fazer o próprio domínio
            # resolver para 127.0.0.1, mas o navegador manda o Host dela. Sem esta
            # checagem ela lia `/` (com o token CSRF) e a memória pelas rotas /api/*.
            allowed_hosts, _ = allowed_sets(self.server.server_port)
            if (self.client_address[0] not in {"127.0.0.1", "::1"}
                    or self.headers.get("Host") not in allowed_hosts):
                self._send(b"Acesso negado: o painel responde somente em 127.0.0.1 e localhost.",
                           "text/plain; charset=utf-8", 403)
                return
            url = urllib.parse.urlparse(self.path)
            params = {key: values[-1] for key, values in urllib.parse.parse_qs(url.query).items()}
            if url.path == "/healthz":
                self._health()
                return
            principal = None
            if auth_service is not None:
                if url.path in {"/login", "/login/"}:
                    from .login_page import render_login
                    self._send(render_login(token, has_users=auth_service.user_count() > 0).encode("utf-8"),
                               "text/html; charset=utf-8")
                    return
                publico = (url.path.startswith("/api/auth/") or url.path in FONT_ASSETS
                           or url.path == "/assets/nexus-mountain.jpg")
                if not publico:
                    principal = self._principal()
                    if principal is None:
                        if url.path.startswith("/api/"):
                            self._json({"error": "Sessão ausente ou expirada. Entre novamente em /login."}, 401)
                        else:
                            self._redirect("/login")
                        return
                    if not self._admit(principal, url.path):
                        return
            elif url.path in {"/login", "/login/"}:
                self._redirect("/")
                return
            if url.path == "/":
                self._send(self._page(HTML, principal), "text/html; charset=utf-8")
                return
            if url.path == "/assets/nexus-mountain.jpg":
                try:
                    self._send(HERO_IMAGE.read_bytes(), "image/jpeg")
                except OSError:
                    self.send_error(404)
                return
            if url.path in FONT_ASSETS:
                font_path, content_type = FONT_ASSETS[url.path]
                try:
                    self._send(font_path.read_bytes(), content_type)
                except OSError:
                    self.send_error(404)
                return

            request_storage = storage.reopen()
            try:
                if url.path.startswith("/api/integrations"):
                    from .integration_api import handle_get
                    owner = integration_owner_for(self)
                    if owner is None:
                        self._json({"error": "Sessão inválida ou ausente: entre para usar a Central de Integrações."}, 401)
                    else:
                        handled = handle_get(
                            url.path, params, storage=request_storage,
                            owner=owner,
                            respond_json=self._json,
                            respond_error=lambda message, status: self._json({"error": message}, status),
                        )
                        if not handled:
                            self.send_error(404)
                elif auth_service is not None and url.path.startswith("/api/auth"):
                    self._auth_dispatch("GET", url.path, None)
                elif url.path == "/api/conversations" or url.path.startswith("/api/conversations/"):
                    self._conversations_get(url.path, params, request_storage)
                elif url.path == "/api/state":
                    self._json({"entities": [entity.to_dict() for entity in request_storage.list()],
                                "metrics": request_storage.metrics()})
                elif url.path in {"/graph", "/api/graph"}:
                    from .graph import build_graph, render_html
                    graph = build_graph(request_storage, anonymize=params.get("demo") == "1",
                                        project=(params.get("project") or None))
                    if url.path == "/api/graph":
                        self._json(graph)
                    else:
                        self._send(render_html(graph).encode("utf-8"), "text/html; charset=utf-8")
                elif (url.path == "/api/projects" or url.path.startswith("/api/projects/")
                      or url.path in {"/api/search", "/api/compile", "/api/approvals",
                                      "/api/integrity", "/api/status", "/api/plan"}):
                    from .memory import MemoryService
                    service = MemoryService(request_storage, vault)
                    if url.path == "/api/projects":
                        self._json(service.projects(include_archived=params.get("include_archived", "").lower() == "true"))
                    elif url.path.startswith("/api/projects/"):
                        match = re.fullmatch(r"/api/projects/([a-z0-9-]{1,120})", url.path)
                        if not match:
                            self._json({"error": "Identificador de projeto inválido."}, 400)
                        else:
                            try:
                                self._json(service.project_details(match.group(1)))
                            except KeyError:
                                self._json({"error": "Projeto não encontrado."}, 404)
                    elif url.path == "/api/search":
                        query = params.get("q", "").strip()
                        limit = int(params.get("limit", 10))
                        if not query:
                            raise ValueError("informe o texto da busca")
                        if limit < 1 or limit > 50:
                            raise ValueError("limit deve ficar entre 1 e 50")
                        self._json(service.search(query, params.get("project"), limit=limit, persist_vectors=False))
                    elif url.path == "/api/compile":
                        from .compiler import TaskContextCompiler
                        project = params.get("project", "")
                        if not project:
                            raise ValueError("compile exige project")
                        # GET é leitura: sem métrica e sem cache de vetores gravado (B2).
                        self._json(TaskContextCompiler(service).compile(
                            project, params.get("goal", "Retomar o trabalho"),
                            params.get("role", "executor"), int(params.get("max_tokens", 3000)),
                            record_metric=False))
                    elif url.path == "/api/approvals":
                        self._json(service.list_approvals(params.get("status", "pending")))
                    elif url.path == "/api/integrity":
                        self._json(request_storage.integrity())
                    elif url.path == "/api/status":
                        from .model_registry import load_catalog
                        from .context_core import ContextPort
                        from .excellence_engine import ExcellenceEngine
                        from .adaptive_learning import AdaptiveLearning, SQLiteHistoryBackend
                        catalog = load_catalog()
                        integrity = request_storage.integrity()
                        learning = AdaptiveLearning(SQLiteHistoryBackend(request_storage.db_path))
                        engine = ExcellenceEngine(ContextPort(request_storage, vault), learning=learning).enable_integrated_planner()
                        providers = registry.status()
                        skill_count = len(engine.skill_registry)
                        learning_backend = type(engine.learning.history).__name__
                        agent_dir = Path(__file__).resolve().parent
                        orchestration_exists = (agent_dir / "agent_orchestration.py").is_file()
                        capability_hub_exists = (agent_dir / "capability_hub.py").is_file()
                        oss_catalog_exists = (agent_dir / "oss_catalog.py").is_file()
                        recommendable = catalog.recommendable()
                        api_providers = [
                            provider for provider in providers
                            if provider["name"] in {"anthropic", "openai"}
                        ]
                        api_configured = any(provider["available"] for provider in api_providers)
                        external_status = (
                            "API BYOK configurada; envio habilitado"
                            if api_configured
                            else "API BYOK disponivel; credenciais pendentes"
                        )
                        modules = [
                            {"id":"context","name":"Context Core","phase":"MEMÓRIA","status":"Integrado","tone":"good","detail":"Memória por projeto, compilação AOP e persistência local."},
                            {"id":"intent","name":"Intent Intelligence","phase":"INTELIGÊNCIA","status":"Integrado","tone":"good","detail":"Identifica ação, alvo, entregáveis, restrições e complexidade no planejamento."},
                            {"id":"domain","name":"Domain Intelligence","phase":"INTELIGÊNCIA","status":"Integrado","tone":"good","detail":"Classifica domínio e acrescenta critérios e ferramentas específicos."},
                            {"id":"token","name":"Token Intelligence","phase":"EFICIÊNCIA","status":"Integrado","tone":"good","detail":"Otimiza o contexto antes da recomendação, preservando seções obrigatórias."},
                            {"id":"router","name":"Smart Model Router","phase":"ROTEAMENTO","status":(f"{len(recommendable)} modelos verificados" if recommendable else "Sem modelos verificados"),"tone":("good" if recommendable else "warn"),"detail":(f"{len(catalog.entries)} modelos no catálogo; {len(recommendable)} elegíveis para recomendação." if catalog.entries else "O catálogo distribuído está vazio; o router não inventa modelos nem preços.")},
                            {"id":"skills","name":"Skill Registry + Composer","phase":"SKILLS","status":(f"{skill_count} skills cadastradas" if skill_count else "Nenhuma skill cadastrada"),"tone":("good" if skill_count else "warn"),"detail":"Seleção por domínio, elegibilidade, dependências e orçamento de tokens."},
                            {"id":"benchmark","name":"Outcome Benchmark","phase":"QUALIDADE","status":"Integrado","tone":"good","detail":"Critérios de qualidade por domínio e critérios de aceite do AOP."},
                            {"id":"adaptive","name":"Adaptive Learning","phase":"APRENDIZADO","status":("Histórico em memória" if learning_backend == "InMemoryHistory" else "Histórico persistente"),"tone":("warn" if learning_backend == "InMemoryHistory" else "good"),"detail":f"Backend atual: {learning_backend}; registros locais persistem entre reinícios, sem armazenar prompts ou respostas."},
                            {"id":"planner","name":"Excellence Planner","phase":"PLANEJAMENTO","status":("Integrado" if engine.planner is not None else "Não conectado"),"tone":("good" if engine.planner is not None else "off"),"detail":"Gera etapas, dependências, agentes requeridos e validações proporcionais."},
                            {"id":"orchestration","name":"Agent Orchestration","phase":"EXECUÇÃO","status":("Disponível no código; não integrado" if orchestration_exists else "Não disponível"),"tone":"off","detail":"A execução multiagente com ownership, checkpoints e paralelismo ainda não está ligada ao Planner."},
                            {"id":"capability_hub","name":"Capability Hub","phase":"EXTENSIBILIDADE","status":("Disponível no código; não integrado" if capability_hub_exists else "Não disponível"),"tone":"off","detail":"Descoberta e composição de capacidades ainda não entram no fluxo principal."},
                            {"id":"oss_catalog","name":"Open Source Catalog","phase":"EXTENSIBILIDADE","status":("Disponível no código; não integrado" if oss_catalog_exists else "Não disponível"),"tone":"off","detail":"Catálogo local de projetos open source ainda não é consultado pelo Planner."},
                            {"id":"gateway","name":"Provider Gateway","phase":"INTEGRAÇÕES","status":"Conversas e turnos integrados","tone":"good","detail":"Conversas persistentes, histórico entre turnos e envio protegido por origem local, CSRF e confirmação humana."},
                            {"id":"external","name":"Claude API / OpenAI API","phase":"PROVEDORES","status":external_status,"tone":("good" if api_configured else "warn"),"detail":"Anthropic Messages API e OpenAI Responses API estao disponiveis no backend. Cada cliente usa sua propria API key e paga diretamente ao provedor; assinaturas pessoais nao sao reutilizadas. O envio exige confirmacao humana e protecao CSRF/origem local."},
                        ]
                        self._json({
                            "integrity_ok": bool(integrity.get("ok", False)),
                            "model_count": len(catalog.entries),
                            "recommendable_count": len(recommendable),
                            "skill_count": skill_count,
                            "api_configured": api_configured,
                            "learning_backend": learning_backend,
                            "providers": providers,
                            "modules": modules,
                            "catalog_schema": 1,
                            "catalog_errors": catalog.errors,
                        })
                    elif url.path == "/api/plan":
                        project = params.get("project", "").strip()
                        goal = params.get("goal", "").strip()
                        max_tokens = int(params.get("max_tokens", 6000))
                        strategy = params.get("strategy", "qualidade_maxima")
                        if not project or not goal:
                            raise ValueError("plan exige project e goal")
                        if max_tokens < 300 or max_tokens > 100000:
                            raise ValueError("max_tokens deve ficar entre 300 e 100000")
                        if strategy not in {"qualidade_maxima", "equilibrado", "economico"}:
                            raise ValueError("estratégia inválida")
                        from .context_core import ContextPort
                        from .excellence_engine import ExcellenceEngine
                        from .adaptive_learning import AdaptiveLearning, SQLiteHistoryBackend
                        learning = AdaptiveLearning(SQLiteHistoryBackend(request_storage.db_path))
                        engine = ExcellenceEngine(ContextPort(request_storage, vault), learning=learning).enable_integrated_planner()
                        result = engine.plan(project, goal, max_tokens=max_tokens, strategy=strategy,
                                             record_metric=False)
                        payload = result.to_dict()
                        first_domain = result.domains.domains[0] if result.domains.domains else None
                        payload["dominio"] = first_domain.name if first_domain else "indefinido"
                        self._json(payload)
                else:
                    self.send_error(404)
            except (KeyError, ValueError, PermissionError, OSError) as error:
                self._json({"error": str(error)}, 400)
            finally:
                request_storage.close()

        def do_POST(self):
            from .request_context import set_actor
            set_actor(None)
            allowed_hosts, allowed_origins = allowed_sets(self.server.server_port)
            if (
                self.client_address[0] not in {"127.0.0.1", "::1"}
                or self.headers.get("Host") not in allowed_hosts
                or self.headers.get("Origin") not in allowed_origins
                or self.headers.get("X-Nexus-CSRF") != token
            ):
                self._json({"error": "Requisição local não autorizada."}, 403)
                return
            if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
                self._json({"error": "Content-Type deve ser application/json."}, 415)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._json({"error": "Content-Length inválido."}, 400)
                return
            if length <= 0:
                self._json({"error": "Corpo JSON obrigatório."}, 400)
                return
            if length > 1_048_576:
                self._json({"error": "Corpo excede 1 MB."}, 413)
                return
            try:
                payload = json.loads(self.rfile.read(length))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._json({"error": "JSON inválido."}, 400)
                return
            if not isinstance(payload, dict):
                self._json({"error": "O corpo deve ser um objeto JSON."}, 400)
                return

            path = urllib.parse.urlparse(self.path).path
            # /api/auth/members passa pelo limite do plano (abaixo) antes de ir ao AuthService.
            if auth_service is not None and path.startswith("/api/auth") and path != "/api/auth/members":
                self._auth_dispatch("POST", path, payload)
                return
            if auth_service is not None:
                principal = self._principal()
                if principal is None:
                    self._json({"error": "Sessão ausente ou expirada. Entre novamente em /login."}, 401)
                    return
                if not self._admit(principal, path):
                    return
                if set(principal.roles) <= {"viewer"}:
                    self._json({"error": "Seu papel nesta organização é somente leitura. "
                                         "Peça a um owner ou admin para alterar o papel."}, 403)
                    return
            if auth_service is not None and path == "/api/auth/members":
                self._auth_dispatch("POST", path, payload)
                return
            if path.startswith("/api/integrations"):
                request_storage = None
                try:
                    from .integration_api import handle_post
                    owner = integration_owner_for(self)
                    if owner is None:
                        self._json({"error": "Sessão inválida ou ausente: entre para usar a Central de Integrações."}, 401)
                        return
                    request_storage = storage.reopen()
                    handled = handle_post(
                        path, payload, storage=request_storage,
                        owner=owner,
                        respond_json=self._json,
                        respond_error=lambda message, status: self._json({"error": message}, status),
                    )
                    if not handled:
                        self._json({"error": "Rota não encontrada."}, 404)
                finally:
                    if request_storage is not None:
                        request_storage.close()
                return
            if path == "/api/projects":
                request_storage = None
                try:
                    name = payload.get("name", "")
                    description = payload.get("description", "")
                    project_path = payload.get("path", "")
                    project_type = payload.get("project_type", "workspace")
                    if not all(isinstance(value, str) for value in (name, description, project_path, project_type)):
                        raise ValueError("Nome, descrição, caminho e tipo devem ser textos.")
                    from .memory import MemoryService
                    request_storage = storage.reopen()
                    created = MemoryService(request_storage, vault).create_project(
                        name, description, project_path, project_type=project_type,
                    )
                    self._json(created, 201)
                except (ValueError, PermissionError) as error:
                    self._json({"error": str(error)}, 400)
                except Exception:
                    self._json({"error": "Falha interna ao criar o projeto."}, 500)
                finally:
                    if request_storage is not None:
                        request_storage.close()
                return
            project_action = re.fullmatch(
                r"/api/projects/([a-z0-9-]{1,120})/(update|archive|restore|aop|confirm-aop)", path,
            )
            if project_action:
                request_storage = None
                slug, action = project_action.groups()
                try:
                    from .memory import MemoryService
                    request_storage = storage.reopen()
                    service = MemoryService(request_storage, vault)
                    if action == "update":
                        editable_fields = {"name", "description", "path", "paths", "project_type", "sources"}
                        changes = {key: value for key, value in payload.items() if key in editable_fields}
                        if any(key not in editable_fields for key in payload):
                            raise ValueError("Campo de projeto não editável.")
                        if not all(isinstance(value, str) for key, value in changes.items() if key in {"name", "description", "path", "project_type"}):
                            raise ValueError("Campos textuais de projeto devem ser texto.")
                        created = service.update_project(slug, **changes, human=True)
                        self._json(created)
                    elif action == "archive":
                        self._json(service.archive_project(slug, human=True, reason=str(payload.get("reason", ""))))
                    elif action == "restore":
                        self._json(service.restore_project(slug, human=True))
                    elif action == "aop":
                        section = payload.get("section")
                        body = payload.get("body")
                        if not isinstance(section, str) or not isinstance(body, str):
                            raise ValueError("section e body devem ser texto.")
                        self._json(service.update_aop_section(slug, section, body, human=True))
                    else:
                        self._json(service.confirm_aop(slug, human=True))
                except KeyError as error:
                    self._json({"error": f"Projeto não encontrado: {error}"}, 404)
                except (ValueError, PermissionError) as error:
                    self._json({"error": str(error)}, 400)
                except Exception:
                    self._json({"error": "Falha interna ao atualizar o projeto."}, 500)
                finally:
                    if request_storage is not None:
                        request_storage.close()
                return
            is_prepare = path == "/api/prepare"
            if is_prepare:
                provider_name = str(payload.get("provider", "")).strip()
                project = str(payload.get("project", "")).strip()
                message = str(payload.get("message", "")).strip()
                strategy = str(payload.get("strategy", "qualidade_maxima"))
                # O painel manda `null` na primeira preparação; `str(None)` virava
                # o id "None" e a preparação respondia 404.
                raw_conversation = payload.get("conversation_id")
                if raw_conversation is not None and not isinstance(raw_conversation, str):
                    self._json({"error": "conversation_id deve ser texto."}, 400)
                    return
                conversation_id = (raw_conversation or "").strip() or None
                if conversation_id is not None and len(conversation_id) > 64:
                    self._json({"error": "conversation_id inválido."}, 400)
                    return
                try:
                    max_tokens = int(payload.get("max_tokens", 6000))
                except (TypeError, ValueError):
                    self._json({"error": "max_tokens deve ser inteiro."}, 400)
                    return
                if provider_name not in allowed:
                    self._json({"error": "Provedor não autorizado nesta interface."}, 403)
                    return
                if not project or len(project) > 128 or not message or len(message) > 50_000:
                    self._json({"error": "Projeto e mensagem são obrigatórios (mensagem até 50.000 caracteres)."}, 400)
                    return
                if max_tokens < 300 or max_tokens > 100_000:
                    self._json({"error": "max_tokens deve ficar entre 300 e 100.000."}, 400)
                    return
                if strategy not in {"qualidade_maxima", "equilibrado", "economico"}:
                    self._json({"error": "Estratégia inválida."}, 400)
                    return
                request_storage = None
                try:
                    from .context_core import ContextPort
                    from .gateway import Gateway, ProviderUnavailable
                    from .excellence_engine import ExcellenceEngine
                    from .adaptive_learning import AdaptiveLearning, SQLiteHistoryBackend
                    from .compiler import ContextoObrigatorioNaoCabe
                    provider = registry.get(provider_name)
                    availability = provider.availability()
                    if not availability.available or provider.mode not in {"auto", "manual"}:
                        raise ProviderUnavailable(availability.reason or "Provedor não disponível.", provider_name)
                    request_storage = storage.reopen()
                    core = ContextPort(request_storage, vault)
                    learning = AdaptiveLearning(SQLiteHistoryBackend(request_storage.db_path))
                    engine = ExcellenceEngine(core, learning=learning).enable_integrated_planner()
                    result = engine.plan(project, message, max_tokens=max_tokens, strategy=strategy)
                    plan_payload = result.to_dict()
                    gateway = Gateway(core, registry)
                    prepared = gateway.prepare_turn_from_package(
                        provider_name, message, result.optimization.package, plan_payload,
                        conversation_id=conversation_id, max_tokens=max_tokens,
                    )
                    self._json({"plan": plan_payload, "prepared": prepared})
                except ContextoObrigatorioNaoCabe as error:
                    self._json({"error": str(error)}, 422)
                except ProviderUnavailable as error:
                    self._json({"error": str(error)}, 409)
                except KeyError as error:
                    self._json({"error": f"Projeto ou conversa não encontrado: {error}"}, 404)
                except (ValueError, TypeError, PermissionError) as error:
                    self._json({"error": str(error)}, 400)
                except Exception:
                    self._json({"error": "Falha interna ao preparar o contexto."}, 500)
                finally:
                    if request_storage is not None:
                        request_storage.close()
                return

            manual_match = re.fullmatch(r"/api/conversations/([A-Za-z0-9-]+)/manual-response", path)
            if manual_match:
                self._manual_response(manual_match.group(1), payload)
                return

            is_new = path == "/api/send"
            match = re.fullmatch(r"/api/conversations/([A-Za-z0-9-]+)/turn", path)
            if not is_new and not match:
                self._json({"error": "Rota não encontrada."}, 404)
                return
            conversation_id = str(payload.get("conversation_id", "")).strip() if is_new else match.group(1)
            if not conversation_id:
                self._json({"error": "O envio exige uma conversa previamente preparada."}, 400)
                return

            provider_name = str(payload.get("provider", "")).strip()
            if provider_name not in allowed:
                self._json({"error": "Provedor não autorizado nesta interface."}, 403)
                return
            try:
                provider = registry.get(provider_name)
            except Exception:
                self._json({"error": "Provedor não registrado."}, 404)
                return
            if provider.mode != "auto":
                self._json({"error": "Este provedor não aceita envio automático."}, 409)
                return
            availability = provider.availability()
            if not availability.available:
                self._json({"error": availability.reason or "Provedor não configurado."}, 409)
                return

            message = str(payload.get("message", "")).strip()
            if not message or len(message) > 50_000:
                self._json({"error": "Mensagem obrigatória (máximo 50.000 caracteres)."}, 400)
                return
            try:
                max_tokens = int(payload.get("max_tokens", 6000))
            except (TypeError, ValueError):
                self._json({"error": "max_tokens deve ser inteiro."}, 400)
                return
            if max_tokens < 300 or max_tokens > 100_000:
                self._json({"error": "max_tokens deve ficar entre 300 e 100.000."}, 400)
                return

            prepared_id = str(payload.get("prepared_id", "")).strip()
            if not prepared_id or len(prepared_id) > 64:
                self._json({"error": "O envio exige um pacote preparado e revisado."}, 400)
                return

            request_storage = None
            created_conversation_id = conversation_id
            try:
                from .context_core import ContextPort
                from .gateway import (
                    Gateway, GatewayError, InterfaceChanged, ProviderTimeout,
                    ProviderUnavailable,
                )
                from .compiler import ContextoObrigatorioNaoCabe
                request_storage = storage.reopen()
                core = ContextPort(request_storage, vault)
                gateway = Gateway(core, registry)
                conversation = gateway.conversation(conversation_id)
                turn = gateway.send_turn(
                    conversation_id, provider_name, message,
                    max_tokens=max_tokens, prepared_id=prepared_id,
                )
                executions = gateway.executions(turn["id"])
                execution = executions[-1] if executions else {}
                current = gateway.conversation(created_conversation_id)
                self._json({
                    "conversation": {
                        "id": current["id"],
                        "project": current["project"],
                        "goal": current["goal"],
                        "status": current["status"],
                        "turn_count": len(current["turns"]),
                    },
                    "turn": {
                        "id": turn["id"],
                        "index": turn["index"],
                        "status": turn["status"],
                        "history_resent": turn["history_resent"],
                        "context_digest": turn["context_digest"],
                        "prepared_id": turn["prepared_id"],
                    },
                    "execution": execution,
                    "executions": executions,
                })
            except ContextoObrigatorioNaoCabe as error:
                self._json({"error": str(error), "conversation_id": created_conversation_id}, 422)
            except ProviderUnavailable as error:
                self._json({"error": str(error), "conversation_id": created_conversation_id}, 409)
            except ProviderTimeout as error:
                self._json({"error": str(error), "conversation_id": created_conversation_id}, 504)
            except InterfaceChanged as error:
                self._json({"error": str(error), "conversation_id": created_conversation_id}, 502)
            except GatewayError as error:
                self._json({
                    "error": str(error),
                    "conversation_id": created_conversation_id,
                    "kind": error.kind,
                    "retryable": error.retryable,
                }, 502)
            except KeyError as error:
                self._json({"error": f"Conversa ou projeto não encontrado: {error}"}, 404)
            except (ValueError, TypeError) as error:
                self._json({"error": str(error)}, 400)
            except Exception:
                self._json({"error": "Falha interna ao processar o envio."}, 500)
            finally:
                if request_storage is not None:
                    request_storage.close()

        def _conversations_get(self, path: str, params: dict, request_storage: Storage) -> None:
            """Lista e detalhe de conversas para retomada. Somente leitura.

            O detalhe não devolve o `prompt_sent` inteiro: ele carrega o pacote
            compilado mais o histórico reenviado (até ~4 caracteres por token do
            limite, centenas de KB por turno). Vão uma prévia, o tamanho e o
            digest, que é o que identifica o conteúdo enviado. A resposta vai
            truncada pelo mesmo motivo (o registro manual aceita até 200.000
            caracteres); o texto completo continua no banco e o reenvio do
            histórico ao provedor é feito pelo Gateway, não por esta rota.
            """
            from .context_core import ContextPort
            from .gateway import Gateway
            gateway = Gateway(ContextPort(request_storage, vault), registry)

            def cut(text, limit: int) -> tuple[str, int, bool]:
                text = str(text or "")
                return text[:limit], len(text), len(text) > limit

            if path == "/api/conversations":
                project = params.get("project", "").strip() or None
                if project is not None and len(project) > 128:
                    raise ValueError("project acima de 128 caracteres")
                try:
                    limit = int(params.get("limit", 50))
                except ValueError:
                    raise ValueError("limit deve ser inteiro") from None
                items = gateway.list_conversations(project, limit=limit)
                for item in items:
                    item["goal"], item["goal_chars"], item["goal_truncated"] = cut(item["goal"], LIST_GOAL_CHARS)
                self._json({"project": project, "limit": limit, "conversations": items})
                return

            match = re.fullmatch(r"/api/conversations/([A-Za-z0-9-]{1,64})", path)
            if not match:
                self._json({"error": "Rota não encontrada."}, 404)
                return
            try:
                conversation = gateway.conversation(match.group(1))
            except (KeyError, ValueError):
                self._json({"error": f"Conversa não encontrada: {match.group(1)}"}, 404)
                return
            turns = []
            for turn in conversation["turns"]:
                executions = gateway.executions(turn["id"])
                last = executions[-1] if executions else None
                message, message_chars, message_truncated = cut(turn["message"], DETAIL_TEXT_CHARS)
                prompt, prompt_chars, prompt_truncated = cut(turn["prompt_sent"], PROMPT_PREVIEW_CHARS)
                item = {
                    "id": turn["id"], "index": turn["index"], "status": turn["status"],
                    "message": message, "message_chars": message_chars, "message_truncated": message_truncated,
                    "history_resent": turn["history_resent"], "context_tokens": turn["context_tokens"],
                    "context_digest": turn["context_digest"], "prepared_id": turn["prepared_id"],
                    "prompt_sent": prompt, "prompt_sent_chars": prompt_chars,
                    "prompt_sent_truncated": prompt_truncated,
                    "executions_count": len(executions), "last_execution": None,
                }
                if last is not None:
                    response, response_chars, response_truncated = cut(last["response"], DETAIL_TEXT_CHARS)
                    item["last_execution"] = {
                        "id": last["id"], "provider": last["provider"], "model": last["model"],
                        "status": last["status"], "started_at": last["started_at"],
                        "finished_at": last["finished_at"], "cost": last["cost"],
                        "tokens_actual": last["tokens_actual"], "safe_to_retry": last["safe_to_retry"],
                        "error": last["error"], "response": response, "response_chars": response_chars,
                        "response_truncated": response_truncated,
                    }
                turns.append(item)
            goal, goal_chars, goal_truncated = cut(conversation["goal"], DETAIL_TEXT_CHARS)
            self._json({"id": conversation["id"], "project": conversation["project"],
                        "goal": goal, "goal_chars": goal_chars, "goal_truncated": goal_truncated,
                        "status": conversation["status"], "turn_count": len(turns), "turns": turns})

        def _manual_response(self, conversation_id: str, payload: dict) -> None:
            """Fallback manual: grava a resposta colada contra o pacote revisado.

            Nada sai da máquina aqui. CSRF, origem e Content-Type já foram
            conferidos em do_POST, como em qualquer escrita.
            """
            if "manual" not in allowed:
                self._json({"error": "Fallback manual não autorizado nesta interface."}, 403)
                return
            message = str(payload.get("message", "")).strip()
            response_text = str(payload.get("response", ""))
            model = str(payload.get("model", "") or "").strip()
            prepared_id = str(payload.get("prepared_id", "")).strip()
            try:
                max_tokens = int(payload.get("max_tokens", 6000))
            except (TypeError, ValueError):
                self._json({"error": "max_tokens deve ser inteiro."}, 400)
                return
            if not prepared_id or len(prepared_id) > 64:
                self._json({"error": "O registro exige um pacote preparado e revisado."}, 400)
                return
            if not message or len(message) > 50_000:
                self._json({"error": "Mensagem obrigatória (máximo 50.000 caracteres)."}, 400)
                return
            if not response_text.strip():
                self._json({"error": "Cole a resposta recebida antes de registrar."}, 400)
                return
            if len(model) > 128:
                self._json({"error": "Identificador de modelo acima de 128 caracteres."}, 400)
                return
            request_storage = None
            try:
                from .context_core import ContextPort
                from .gateway import Gateway
                request_storage = storage.reopen()
                gateway = Gateway(ContextPort(request_storage, vault), registry)
                turn = gateway.record_manual_turn(
                    conversation_id, message, response_text, prepared_id=prepared_id,
                    max_tokens=max_tokens, model=model or None,
                )
                execution = gateway.executions(turn["id"])[-1]
                current = gateway.conversation(conversation_id)
                self._json({
                    "conversation": {"id": current["id"], "project": current["project"],
                                     "goal": current["goal"], "status": current["status"],
                                     "turn_count": len(current["turns"])},
                    "turn": {"id": turn["id"], "index": turn["index"], "status": turn["status"],
                             "history_resent": turn["history_resent"],
                             "context_digest": turn["context_digest"], "prepared_id": turn["prepared_id"]},
                    "execution": execution,
                })
            except KeyError as error:
                self._json({"error": f"Conversa ou pacote não encontrado: {error}"}, 404)
            except (ValueError, TypeError) as error:
                self._json({"error": str(error)}, 400)
            except Exception:
                self._json({"error": "Falha interna ao registrar a resposta."}, 500)
            finally:
                if request_storage is not None:
                    request_storage.close()

        def log_message(self, format, *args):
            return

        def log_request(self, code="-", size="-"):
            # Log de acesso estruturado (uma linha JSON por requisição) só com
            # NEXUS_ACCESS_LOG=json. Sem query string, corpo, cookie ou email.
            if access_log_json:
                linha = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "method": self.command,
                         "path": urllib.parse.urlsplit(self.path or "").path[:200],
                         "status": int(code) if str(code).isdigit() else str(code)}
                sys.stderr.write(json.dumps(linha, ensure_ascii=False) + "\n")

    return DashboardHandler


class ExclusiveHTTPServer(ThreadingHTTPServer):
    """Servidor do painel que nunca divide a porta com outro processo.

    `http.server.HTTPServer` liga `SO_REUSEADDR`. No Windows isso pode deixar um
    segundo servidor ouvindo na mesma porta de um primeiro, cada um aberto num
    workspace diferente, e o navegador fala com qualquer um dos dois. Aqui o
    reuso fica desligado e, no Windows, a porta é reservada com
    `SO_EXCLUSIVEADDRUSE`: o segundo `bind` falha com `OSError`.
    """

    allow_reuse_address = False
    daemon_threads = True
    request_queue_size = 64  # com o padrão de 5, uma rajada de pedidos da própria tela era recusada

    def server_bind(self) -> None:
        exclusivo = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusivo is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusivo, 1)
        super().server_bind()


def validate_public_origin(origin: str | None) -> str | None:
    """`NEXUS_PUBLIC_ORIGIN`: só esquema + host[:porta]; HTTPS fora do loopback."""
    if not origin:
        return None
    parts = urllib.parse.urlsplit(origin.strip())
    if parts.scheme not in {"https", "http"} or not parts.hostname or parts.path not in {"", "/"} \
            or parts.query or parts.fragment or parts.username or parts.password:
        raise ValueError("NEXUS_PUBLIC_ORIGIN deve ser só esquema e host, ex.: https://nexus.exemplo.com")
    if parts.scheme == "http" and parts.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Fora do loopback o painel exige HTTPS (o cookie de sessão é Secure).")
    return f"{parts.scheme}://{parts.netloc}"


def serve(storage: Storage, host: str = "127.0.0.1", port: int = 8766, vault: str | Path | None = None,
          *, auth: bool = True, public_origin: str | None = None) -> None:
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise PermissionError("O painel é somente local; expor em rede exige decisão humana explícita.")
    import os
    public_origin = validate_public_origin(public_origin or os.environ.get("NEXUS_PUBLIC_ORIGIN"))
    if public_origin and not auth:
        raise PermissionError("Com endereço público o login é obrigatório; remova --single-user.")
    auth_service = None
    if auth:
        from .auth_runtime import build_auth_service
        auth_service = build_auth_service(storage.data_dir,
                                          secure_cookie=bool(public_origin and public_origin.startswith("https://")))
        if auth_service.user_count() == 0:
            print("Nenhuma conta nesta instância. Crie o dono antes de entrar:\n"
                  "  python -m agent create-admin --workspace <pasta> --email voce@exemplo.com --name \"Seu nome\"",
                  file=sys.stderr, flush=True)
    servidor = ExclusiveHTTPServer((host, port), handler(storage, vault, auth_service=auth_service,
                                                         public_origin=public_origin))
    # O endereço só é anunciado depois que a porta foi de fato reservada.
    print(f"Dashboard: http://{host}:{port}", flush=True)
    servidor.serve_forever()
