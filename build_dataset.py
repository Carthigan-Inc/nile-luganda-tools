#!/usr/bin/env python3
"""
Generator and strict schema validator for carthigan-research/Nile-Luganda-Tools v1.1.

Targets ~6,000 deduplicated, schema-validated examples across:
- All 22 Ramesses mobile assistant tools (single-turn & multi-turn reference turns)
- Multi-tool chains (2 calls in one turn)
- Missing-argument clarification turns (assistant asks instead of hallucinating)
- Hard-negative & general no_tool turns (questions/comments mentioning tool keywords,
  Ugandan culture, East African clock math, UGX math, code, translations, identity)
Balanced ~50/50 between natural Luganda and Kampala Luglish (code-switching).
"""

from __future__ import annotations

import csv
import json
import random
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

SEED = 20261202
TARGET_TOTAL = 6000
OUT_DIR = Path(__file__).resolve().parent

# Exact 22 tool schemas extracted from Ramesses Kotlin source
TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    "create_note": {
        "name": "create_note",
        "description": "Create note.",
        "requires_confirmation": False,
        "category": "notes_todos",
        "parameters": {
            "type": "object",
            "properties": {"title": {"type": "string"}, "body": {"type": "string"}},
            "required": ["body"],
        },
    },
    "edit_note": {
        "name": "edit_note",
        "description": "Edit note by id.",
        "requires_confirmation": False,
        "category": "notes_todos",
        "parameters": {
            "type": "object",
            "properties": {
                "id": {"type": "integer"},
                "title": {"type": "string"},
                "body": {"type": "string"},
            },
            "required": ["id"],
        },
    },
    "search_notes": {
        "name": "search_notes",
        "description": "Search notes.",
        "requires_confirmation": False,
        "category": "notes_todos",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    "add_todo": {
        "name": "add_todo",
        "description": "Add to-do.",
        "requires_confirmation": False,
        "category": "notes_todos",
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    "complete_todo": {
        "name": "complete_todo",
        "description": "Complete to-do by id.",
        "requires_confirmation": False,
        "category": "notes_todos",
        "parameters": {
            "type": "object",
            "properties": {"id": {"type": "integer"}},
            "required": ["id"],
        },
    },
    "list_todos": {
        "name": "list_todos",
        "description": "List to-dos.",
        "requires_confirmation": False,
        "category": "notes_todos",
        "parameters": {"type": "object", "properties": {}},
    },
    "remember_fact": {
        "name": "remember_fact",
        "description": "Save a user fact.",
        "requires_confirmation": False,
        "category": "memory",
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    "forget_fact": {
        "name": "forget_fact",
        "description": "Forget saved fact.",
        "requires_confirmation": False,
        "category": "memory",
        "parameters": {
            "type": "object",
            "properties": {"id": {"type": "integer"}, "text": {"type": "string"}},
        },
    },
    "set_alarm": {
        "name": "set_alarm",
        "description": "Set alarm.",
        "requires_confirmation": True,
        "category": "alarms_timers",
        "parameters": {
            "type": "object",
            "properties": {
                "hour": {"type": "integer"},
                "minute": {"type": "integer"},
                "time": {"type": "string", "description": "HH:MM"},
                "message": {"type": "string"},
            },
        },
    },
    "set_timer": {
        "name": "set_timer",
        "description": "Start timer.",
        "requires_confirmation": True,
        "category": "alarms_timers",
        "parameters": {
            "type": "object",
            "properties": {
                "minutes": {"type": "integer"},
                "length_seconds": {"type": "integer"},
                "message": {"type": "string"},
            },
        },
    },
    "create_reminder": {
        "name": "create_reminder",
        "description": "Create reminder.",
        "requires_confirmation": True,
        "category": "reminders_calendar",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "date": {"type": "string", "description": "YYYY-MM-DD/weekday"},
                "time": {"type": "string", "description": "HH:MM"},
                "in_minutes": {"type": "integer"},
            },
            "required": ["title"],
        },
    },
    "update_reminder": {
        "name": "update_reminder",
        "description": "Update or cancel reminder.",
        "requires_confirmation": True,
        "category": "reminders_calendar",
        "parameters": {
            "type": "object",
            "properties": {
                "id": {"type": "integer"},
                "title": {"type": "string"},
                "date": {"type": "string"},
                "time": {"type": "string"},
                "cancel": {"type": "boolean"},
            },
            "required": ["id"],
        },
    },
    "add_calendar_event": {
        "name": "add_calendar_event",
        "description": "Add calendar event.",
        "requires_confirmation": True,
        "category": "reminders_calendar",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "date": {"type": "string", "description": "YYYY-MM-DD/weekday"},
                "time": {"type": "string", "description": "HH:MM"},
                "duration_minutes": {"type": "integer"},
            },
            "required": ["title"],
        },
    },
    "toggle_flashlight": {
        "name": "toggle_flashlight",
        "description": "Toggle flashlight.",
        "requires_confirmation": True,
        "category": "device",
        "parameters": {
            "type": "object",
            "properties": {"on": {"type": "boolean"}},
            "required": ["on"],
        },
    },
    "open_app": {
        "name": "open_app",
        "description": "Open app by name.",
        "requires_confirmation": True,
        "category": "device",
        "parameters": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    "open_settings": {
        "name": "open_settings",
        "description": "Open settings panel.",
        "requires_confirmation": True,
        "category": "device",
        "parameters": {
            "type": "object",
            "properties": {"panel": {"type": "string", "enum": ["wifi", "bluetooth", "location"]}},
            "required": ["panel"],
        },
    },
    "call_contact": {
        "name": "call_contact",
        "description": "Dial contact or number.",
        "requires_confirmation": True,
        "category": "calls_sms",
        "parameters": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "number": {"type": "string"}},
        },
    },
    "send_sms": {
        "name": "send_sms",
        "description": "Draft SMS.",
        "requires_confirmation": True,
        "category": "calls_sms",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "number": {"type": "string"},
                "text": {"type": "string"},
            },
        },
    },
    "whatsapp_send": {
        "name": "whatsapp_send",
        "description": "Draft WhatsApp message.",
        "requires_confirmation": True,
        "category": "whatsapp",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "number": {"type": "string"},
                "text": {"type": "string"},
            },
            "required": ["text"],
        },
    },
    "whatsapp_share": {
        "name": "whatsapp_share",
        "description": "Share text on WhatsApp.",
        "requires_confirmation": True,
        "category": "whatsapp",
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    "whatsapp_read": {
        "name": "whatsapp_read",
        "description": "Read recent WhatsApp messages.",
        "requires_confirmation": False,
        "category": "whatsapp",
        "parameters": {
            "type": "object",
            "properties": {"chat": {"type": "string"}},
        },
    },
    "whatsapp_reply": {
        "name": "whatsapp_reply",
        "description": "Reply to WhatsApp chat.",
        "requires_confirmation": True,
        "category": "whatsapp",
        "parameters": {
            "type": "object",
            "properties": {"chat": {"type": "string"}, "text": {"type": "string"}},
            "required": ["chat", "text"],
        },
    },
}

CATEGORY_TOOL_SUBSETS: dict[str, list[str]] = {
    "notes_todos": ["create_note", "edit_note", "search_notes", "add_todo", "complete_todo", "list_todos"],
    "memory": ["remember_fact", "forget_fact"],
    "alarms_timers": ["set_alarm", "set_timer", "create_reminder"],
    "reminders_calendar": ["create_reminder", "update_reminder", "add_calendar_event"],
    "device": ["toggle_flashlight", "open_app", "open_settings"],
    "calls_sms": ["call_contact", "send_sms", "whatsapp_send"],
    "whatsapp": ["whatsapp_send", "whatsapp_share", "whatsapp_read", "whatsapp_reply", "send_sms"],
    "multi_tool": ["create_note", "add_todo", "remember_fact", "create_reminder", "set_alarm"],
    "no_tool": [],
}

SYSTEM_WITH_TOOLS = (
    "You are Ramesses, a private offline AI assistant from Carthigan running locally on this phone. "
    "Understand Luganda, Kampala Luglish (Luganda-English code-switching), and English. "
    "Be brief and helpful. Only call a tool when the user asks to perform an action; otherwise reply in plain text."
)

SYSTEM_PLAIN_CHAT = (
    "You are Ramesses, a private offline AI assistant from Carthigan running locally on this phone. "
    "Understand Luganda, Kampala Luglish (Luganda-English code-switching), and English. "
    "Reply briefly and helpfully in plain text."
)

CONTACTS = [
    "Maama", "Taata", "Jajja", "Ssenga", "Kojja", "Sarah", "Nakato", "Babirye",
    "Wasswa", "Kato", "Mukasa", "Namono", "Ssemakula", "Nambi", "Lule", "Kigozi",
    "Nabukenya", "Kaggwa", "Kibuuka", "Nalubega", "Ssewanyana", "Namukasa",
    "Mugisha", "Ainomugisha", "Okello", "Auma", "Opio", "Apio", "Nankya",
    "Lubega", "Kasule", "Muwonge", "Nansubuga", "Bukenya", "Sentongo",
    "Mbabazi", "Tumusiime", "Byaruhanga", "Atuhaire", "David", "Grace", "Moses",
    "Brian", "Esther", "Ivan", "Amina", "Hassan", "Patience", "Ronald", "Brenda",
    "Joel", "Prossy", "Denis", "Faith", "Daniel", "Sharon", "Trevor", "Ruth",
    "Samuel", "Beatrice", "Kalanzi", "Nagawa", "Matovu", "Kaye",
]

PLACES = [
    "Kampala", "Entebbe", "Wakiso", "Ntinda", "Wandegeya", "Nakasero", "Makerere",
    "Kyambogo", "Kira", "Naalya", "Bukoto", "Kololo", "Muyenga", "Makindye",
    "Rubaga", "Kawempe", "Bweyogerere", "Mukono", "Jinja", "Mbarara", "Gulu",
    "Mbale", "Fort Portal", "Masaka", "Lira", "Arua", "Hoima", "Kabale",
    "Owino", "Kikuubo", "Mulago", "Mengo", "Nsambya", "Munyonyo", "Bugolobi",
]

UG_NUMBERS = [
    "0772456789", "0782112233", "0701998877", "0752334455", "0774667788",
    "0704556677", "+256772889900", "+256701223344", "0788123456", "0756987654",
    "0779345678", "0702654321", "0771234567", "0784567890", "0705112244",
    "0758776655", "+256782990011", "+256752443322", "0776543210", "0706789012",
    "0781334455", "0773221100", "0754889977", "0708332211", "+256774112233",
    "0777890123", "0703445566", "0789112233", "0751667788", "0775998811",
]

APPS = [
    "WhatsApp", "YouTube", "Chrome", "Camera", "Spotify", "Maps", "Calculator",
    "Calendar", "Gmail", "Clock", "Gallery", "Settings", "Telegram", "Files",
    "Notes", "Phone", "Messages", "Firefox", "TikTok", "Boomplay", "SafeBoda",
    "Uber", "MyMTN", "MTN MoMo", "Airtel Money", "Stanbic", "Centenary",
    "Jumia", "Instagram", "Facebook", "X", "LinkedIn", "Zoom", "Google Meet",
    "Drive", "Docs", "PDF Reader", "Bible", "Duolingo", "Recorder", "Compass",
    "Weather", "Radio", "Play Store",
]

# East African Luganda clock conventions (ssaawa emu = 7:00, kkumi n'ebbiri = 6:00, etc.)
LUGANDA_TIMES = [
    ("ssaawa kkumi n'emu ez'ekiro", 5, 0),
    ("ssaawa kkumi n'emu n'ekitundu ez'enkya", 5, 30),
    ("ssaawa kkumi n'ebbiri ez'enkya", 6, 0),
    ("ssaawa kkumi n'ebbiri n'eddakiika kkumi na ttaano ez'enkya", 6, 15),
    ("ssaawa kkumi n'ebbiri n'ekitundu ez'enkya", 6, 30),
    ("ssaawa emu ez'enkya", 7, 0),
    ("ssaawa emu n'eddakiika kkumi na ttaano ez'enkya", 7, 15),
    ("ssaawa emu n'ekitundu ez'enkya", 7, 30),
    ("ssaawa bbiri ez'enkya", 8, 0),
    ("ssaawa bbiri n'ekitundu ez'enkya", 8, 30),
    ("ssaawa ssatu ez'enkya", 9, 0),
    ("ssaawa ssatu n'ekitundu ez'enkya", 9, 30),
    ("ssaawa nnya ez'enkya", 10, 0),
    ("ssaawa nnya n'ekitundu ez'enkya", 10, 30),
    ("ssaawa ttaano ez'enkya", 11, 0),
    ("ssaawa ttaano n'ekitundu ez'enkya", 11, 30),
    ("ssaawa mukaaga ez'emisana", 12, 0),
    ("ssaawa mukaaga n'ekitundu ez'emisana", 12, 30),
    ("ssaawa musanvu ez'emisana", 13, 0),
    ("ssaawa musanvu n'ekitundu ez'emisana", 13, 30),
    ("ssaawa munaana ez'emisana", 14, 0),
    ("ssaawa munaana n'ekitundu ez'emisana", 14, 30),
    ("ssaawa mwenda ez'akawungeezi", 15, 0),
    ("ssaawa mwenda n'ekitundu ez'akawungeezi", 15, 30),
    ("ssaawa kkumi ez'akawungeezi", 16, 0),
    ("ssaawa kkumi n'ekitundu ez'akawungeezi", 16, 30),
    ("ssaawa kkumi n'emu ez'akawungeezi", 17, 0),
    ("ssaawa kkumi n'emu n'ekitundu ez'akawungeezi", 17, 30),
    ("ssaawa kkumi n'ebbiri ez'akawungeezi", 18, 0),
    ("ssaawa kkumi n'ebbiri n'ekitundu ez'akawungeezi", 18, 30),
    ("ssaawa emu ey'akawungeezi", 19, 0),
    ("ssaawa emu n'ekitundu ez'ekiro", 19, 30),
    ("ssaawa bbiri ez'ekiro", 20, 0),
    ("ssaawa bbiri n'ekitundu ez'ekiro", 20, 30),
    ("ssaawa ssatu ez'ekiro", 21, 0),
    ("ssaawa ssatu n'ekitundu ez'ekiro", 21, 30),
    ("ssaawa nnya ez'ekiro", 22, 0),
    ("ssaawa ttaano ez'ekiro", 23, 0),
]

LUGLISH_TIMES = [
    ("5am", 5, 0), ("5:15am", 5, 15), ("5:30am", 5, 30), ("5:45am", 5, 45),
    ("6am", 6, 0), ("6:15am", 6, 15), ("6:30am", 6, 30), ("6:45am", 6, 45),
    ("7am", 7, 0), ("7:15am", 7, 15), ("7:30am", 7, 30), ("7:45am", 7, 45),
    ("8am", 8, 0), ("8:30am", 8, 30), ("8:45am", 8, 45), ("9am", 9, 0),
    ("9:30am", 9, 30), ("10am", 10, 0), ("10:30am", 10, 30), ("11am", 11, 0),
    ("11:30am", 11, 30), ("12pm", 12, 0), ("12:30pm", 12, 30), ("1pm", 13, 0),
    ("1:30pm", 13, 30), ("2pm", 14, 0), ("2:30pm", 14, 30), ("3pm", 15, 0),
    ("3:30pm", 15, 30), ("4pm", 16, 0), ("4:30pm", 16, 30), ("5pm", 17, 0),
    ("5:30pm", 17, 30), ("6pm", 18, 0), ("6:30pm", 18, 30), ("7pm", 19, 0),
    ("7:30pm", 19, 30), ("8pm", 20, 0), ("8:30pm", 20, 30), ("9pm", 21, 0),
    ("9:30pm", 21, 30), ("10pm", 22, 0), ("10:30pm", 22, 30), ("11pm", 23, 0),
]

DAYS_LUGANDA = [
    ("enkya", "tomorrow"),
    ("leero", "today"),
    ("ku Mmande", "Monday"),
    ("ku Lwakubiri", "Tuesday"),
    ("ku Lwakusatu", "Wednesday"),
    ("ku Lwakuna", "Thursday"),
    ("ku Lwakutaano", "Friday"),
    ("ku Lwomukaaga", "Saturday"),
    ("ku Ssande", "Sunday"),
]

DAYS_LUGLISH = [
    ("tomorrow", "tomorrow"), ("enkya", "tomorrow"), ("tmrw", "tomorrow"),
    ("today", "today"), ("leero", "today"),
    ("Monday", "Monday"), ("Tuesday", "Tuesday"), ("Wednesday", "Wednesday"),
    ("Thursday", "Thursday"), ("Friday", "Friday"), ("Saturday", "Saturday"),
    ("Sunday", "Sunday"), ("2026-12-05", "2026-12-05"), ("2026-12-10", "2026-12-10"),
    ("2026-12-15", "2026-12-15"), ("2026-12-20", "2026-12-20"), ("2026-12-28", "2026-12-28"),
]

DATE_TIME_CONTEXTS = [
    "Tue 1 Dec 2026, 9:15 AM",
    "Wed 2 Dec 2026, 2:30 PM",
    "Thu 3 Dec 2026, 7:45 AM",
    "Fri 4 Dec 2026, 5:10 PM",
    "Sat 5 Dec 2026, 11:00 AM",
    "Sun 6 Dec 2026, 6:20 PM",
    "Mon 7 Dec 2026, 8:00 AM",
    "Tue 8 Dec 2026, 1:05 PM",
]

GROCERIES_LUG = [
    ("amata", "milk"), ("matooke", "matooke"), ("omugaati", "bread"),
    ("amagi", "eggs"), ("ennyaanya", "tomatoes"), ("obutungulu", "onions"),
    ("omuceere", "rice"), ("ebijanjaalo", "beans"), ("omunnyo", "salt"),
    ("sukaali", "sugar"), ("butto", "cooking oil"), ("amajaani", "tea leaves"),
    ("kaawa", "coffee"), ("posho", "posho"), ("ebinyebwa", "groundnuts"),
    ("ennyama", "beef"), ("enkoko", "chicken"), ("ekyennyanja", "fish"),
    ("amazzi g'okunywa", "drinking water"), ("ssabbuuni", "soap"),
    ("eddagala ly'amannyo", "toothpaste"), ("lumonde", "sweet potatoes"),
    ("muwogo", "cassava"), ("obummonde", "Irish potatoes"), ("emboga", "cabbage"),
    ("nakati", "nakati greens"), ("ddoodo", "dodo greens"), ("amenvu", "sweet bananas"),
    ("ovakedo", "avocados"), ("emiyembe", "mangoes"), ("ennanansi", "pineapple"),
    ("enkaliriza", "charcoal"), ("ggasi", "cooking gas"), ("amafuta g'emmotoka", "fuel"),
]

TASKS_PAIR = [
    ("Gula amata", "Buy milk"),
    ("Sasula yaka", "Pay yaka"),
    ("Kubira maama essimu", "Call mum"),
    ("Yoza engoye", "Wash clothes"),
    ("Maliriza assignment ya Python", "Finish Python assignment"),
    ("Genda ku bbanka", "Go to the bank"),
    ("Kima eddagala ku pharmacy", "Pick medicine from pharmacy"),
    ("Tereka empapula z'omusolo", "File tax papers"),
    ("Kebera email za ku mulimu", "Check work emails"),
    ("Gula data ya MTN", "Buy MTN data"),
    ("Longosa laptop", "Fix laptop"),
    ("Sindika report eri mukama wange", "Send report to boss"),
    ("Fumba ekyeggulo", "Cook dinner"),
    ("Tegeka ensawo y'olugendo", "Pack travel bag"),
    ("Ddayo ewa dokita", "Follow up with doctor"),
    ("Sasula rent y'ennyumba", "Pay house rent"),
    ("Sasula amazzi ga NWSC", "Pay NWSC water bill"),
    ("Gula airtime ya Airtel", "Buy Airtel airtime"),
    ("Tereeza ekisenge", "Clean the room"),
    ("Kyusa oil ya mmotoka", "Change car oil"),
    ("Soma essuula ey'okusatu", "Read chapter three"),
    ("Saba passport ku immigration", "Apply for passport"),
    ("Twala engoye ewa dobi", "Drop laundry"),
    ("Kola backup ya fayiro", "Back up files"),
    ("Kima abaana ku ssomero", "Pick kids from school"),
    ("Kebera ebbeeyi ya sseminti", "Check cement prices"),
    ("Wandiika CV empya", "Update CV"),
    ("Gula kalamu ne notebook", "Buy pens and notebook"),
    ("Laba mekanika w'emmotoka", "Visit mechanic"),
    ("Sindikira Jajja ssente ku Mobile Money", "Send Jajja Mobile Money"),
    ("Kola testing ya Android app", "Test Android app"),
    ("Tereka lisiiti za wiiki eno", "Save this week's receipts"),
    ("Kola bajeti y'omwezi", "Make monthly budget"),
    ("Gula bulb empya ey'omu kisenge", "Buy new bedroom bulb"),
    ("Kuba taata essimu", "Call dad"),
    ("Tereka ebitabo mu tterekero", "Organize books"),
    ("Funa omusomesa w'okubala", "Find a math tutor"),
    ("Gula enkaliriza", "Buy charcoal"),
    ("Kebera account ya Stanbic", "Check Stanbic account"),
    ("Genda ku katale ka Nakasero", "Go to Nakasero market"),
]

MSG_BODIES = [
    ("Ntuuse ewaka bulungi", "Arrived home safely"),
    ("Ndi mu kkubo nja mu ddakiika kkumi", "On my way, 10 minutes"),
    ("Nsindikira ennamba yo eya Mobile Money", "Send your Mobile Money number"),
    ("Tujja kusisinkana enkya ku makya", "We will meet tomorrow morning"),
    ("Mwebale nnyo ku buyambi bwo", "Thank you for your help"),
    ("Nnyamba onkubire bw'oba ng'omalirizza", "Please call me when free"),
    ("Nsasudde yaka kati", "Just paid yaka"),
    ("Ndi mu lusisinkano, nja kukukubira oluvannyuma", "In a meeting, will call later"),
    ("Gula amata bw'oba ng'odda ewaka", "Buy milk on your way home"),
    ("Lindako katono ndi mu jam", "Wait a bit, stuck in traffic"),
    ("Wasuze otya? Tujja kulabagana leero?", "Morning, are we meeting today?"),
    ("Nkusindikidde fayiro ku email", "Sent you the file via email"),
    ("Nsindikira location yo", "Send me your location"),
    ("Ntuuse ku gate", "I am at the gate"),
    ("Boda etuuse?", "Has the boda arrived?"),
    ("Nmalirizza omulimu ogwo", "Finished that task"),
    ("Tugende okulya ekyemisana", "Let us go for lunch"),
    ("Onkubira bw'otuuka ewaka", "Call me when you get home"),
    ("Ssente zituuse, webale nnyo", "Money received, thank you"),
    ("Nnyamba ompe ennamba ya dokita", "Please share the doctor's number"),
    ("Enkiiko zitandise kati", "The meeting has started"),
    ("Osiibye otya?", "How has your day been?"),
    ("Webale kutubuulira", "Thanks for letting us know"),
    ("Nsaba tuzzeemu okwogera enkya", "Let us talk again tomorrow"),
    ("Nkusindikidde ssente ku MTN MoMo", "Sent you money on MTN MoMo"),
    ("Tuli mu kkubo okugenda e Entebbe", "On our way to Entebbe"),
    ("Emmere ewedde okufumba", "Food is ready"),
    ("Nja kutuuka ku ssaawa munaana", "I will arrive at 2pm"),
    ("Tewali mutawaana, nkikoze", "No problem, I handled it"),
    ("Nnyamba onnindeko eddakiika ttaano", "Please wait five minutes for me"),
    ("Oli wa kati?", "Where are you now?"),
    ("Nsaba onnyambe ku PDF eyo", "Please help me with that PDF"),
    ("Mwebale okujja ku mbaga", "Thanks for coming to the wedding"),
    ("Ndi ku mulimu nja kuda akawungeezi", "At work, returning this evening"),
    ("Kebera email yo nsindise invoice", "Check your email, I sent the invoice"),
    ("Nkwagaliza olugendo olulungi", "Wishing you a safe journey"),
    ("Nkubire nga otuuse mu tawuni", "Call me once you reach town"),
    ("Ebisale by'essomero tubisasudde", "We paid the school fees"),
    ("Genda ku ddwaliro olabe dokita", "Go to the clinic and see the doctor"),
    ("Sula bulungi, tulabagana enkya", "Good night, see you tomorrow"),
]

EVENTS_PAIR = [
    ("Ensisinkano ya Carthigan", "Carthigan team meeting", 60),
    ("Okuwummula e Jinja", "Jinja weekend trip", 120),
    ("Embaga ya Nakato", "Nakato wedding", 180),
    ("Okukeberwa ku ddwaliro", "Doctor appointment", 45),
    ("Essomo lya AI e Makerere", "Makerere AI lecture", 90),
    ("Okusisinkana abaguzi", "Client demo", 60),
    ("Omuzannyo gw'omupiira", "Football match", 90),
    ("Okusaba ku Ssande", "Sunday church service", 120),
    ("Interview y'omulimu", "Job interview", 60),
    ("Okulya ekyemisana", "Team lunch", 60),
    ("Okutongoza Ramesses", "Ramesses launch call", 45),
    ("Okusoma ne bange", "Study group", 90),
    ("Okukyalira Jajja", "Visit grandmother", 120),
    ("Workshop ya Electronics", "Electronics workshop", 120),
    ("Olukiiko lw'ekika", "Family meeting", 90),
    ("Okuwaayo pulojekiti", "Project defense", 60),
    ("Okutendekebwa mu gym", "Gym session", 60),
    ("Okugenda ku bbanka", "Bank appointment", 45),
    ("Okunona omugenyi e Entebbe", "Entebbe airport pickup", 90),
    ("Okusomesa abaana", "Tutoring session", 60),
    ("Olukiiko lw'ekyalo", "Community meeting", 90),
    ("Okukebera mmotoka", "Car inspection", 60),
    ("Okwogera n'abazadde", "Parents meeting", 60),
    ("Okugula ebintu e Kikuubo", "Kikuubo supply run", 120),
    ("Code review", "Code review session", 45),
    ("Okusaba ku muzigiti", "Friday prayers", 60),
    ("Okuzannya chess", "Chess club", 90),
    ("Okusisinkana munnamateeka", "Lawyer consultation", 60),
    ("Okutongoza website", "Website deployment", 60),
    ("Okukyala e Mukono", "Mukono visit", 120),
]


def public_tool_schema(name: str) -> dict[str, Any]:
    s = TOOL_SCHEMAS[name]
    out: dict[str, Any] = {"name": s["name"], "description": s["description"]}
    if s["parameters"].get("properties"):
        out["parameters"] = s["parameters"]
    return out


def format_py_value(v: Any) -> str:
    if isinstance(v, bool):
        return "True" if v else "False"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        escaped = v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{escaped}"'
    return json.dumps(v, ensure_ascii=False)


def format_tool_calls(calls: list[dict[str, Any]]) -> str:
    parts = []
    for c in calls:
        args = c.get("arguments", {})
        arg_str = ", ".join(f"{k}={format_py_value(v)}" for k, v in args.items())
        parts.append(f"{c['name']}({arg_str})")
    return "<|tool_call_start|>[" + ", ".join(parts) + "]<|tool_call_end|>"


def make_system_prompt(
    tool_names: list[str],
    date_time: str,
    memory_facts: list[str] | None = None,
    recent_actions: list[str] | None = None,
) -> str:
    lines = [SYSTEM_WITH_TOOLS if tool_names else SYSTEM_PLAIN_CHAT]
    if tool_names:
        arr = [public_tool_schema(n) for n in sorted(tool_names)]
        lines.append(
            "List of tools: "
            + json.dumps(arr, ensure_ascii=False, separators=(",", ":"))
            + '\n\nTo call a tool, respond with <|tool_call_start|>[function_name(arg="value")]<|tool_call_end|>. '
            + "If no tool is needed, reply in plain text."
        )
    if memory_facts:
        lines.append("Memory:\n" + "\n".join(f"- {f}" for f in memory_facts))
    if recent_actions:
        lines.append("Recent actions:\n" + "\n".join(f"- {a}" for a in recent_actions))
    lines.append(f"Current time: {date_time}")
    return "\n\n".join(lines)


def build_example(
    *,
    register: str,
    expected_tool: str,
    user_text: str,
    tool_calls: list[dict[str, Any]],
    rng: random.Random,
    category: str | None = None,
    tool_subset_override: list[str] | None = None,
    memory_facts: list[str] | None = None,
    recent_actions: list[str] | None = None,
    tool_result_text: str | None = None,
    final_assistant_text: str | None = None,
    plain_assistant_text: str | None = None,
    turn_type: str = "single_turn",
) -> dict[str, Any]:
    if not tool_calls:
        cat = category or "no_tool"
        tool_subset = tool_subset_override if tool_subset_override is not None else []
        requires_confirmation = False
    elif len(tool_calls) > 1:
        cat = category or "multi_tool"
        needed = sorted({c["name"] for c in tool_calls})
        tool_subset = tool_subset_override if tool_subset_override is not None else sorted(
            set(CATEGORY_TOOL_SUBSETS["multi_tool"]) | set(needed)
        )
        requires_confirmation = any(TOOL_SCHEMAS[c["name"]]["requires_confirmation"] for c in tool_calls)
    else:
        schema = TOOL_SCHEMAS[tool_calls[0]["name"]]
        cat = category or schema["category"]
        tool_subset = tool_subset_override if tool_subset_override is not None else CATEGORY_TOOL_SUBSETS[cat]
        requires_confirmation = schema["requires_confirmation"]

    dt = rng.choice(DATE_TIME_CONTEXTS)
    system = make_system_prompt(tool_subset, dt, memory_facts, recent_actions)
    messages: list[dict[str, str]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user_text},
    ]

    if not tool_calls:
        assert plain_assistant_text
        messages.append({"role": "assistant", "content": plain_assistant_text})
    else:
        messages.append({"role": "assistant", "content": format_tool_calls(tool_calls)})
        if not requires_confirmation and tool_result_text and final_assistant_text:
            messages.append({"role": "tool", "content": tool_result_text})
            messages.append({"role": "assistant", "content": final_assistant_text})

    return {
        "register": register,
        "category": cat,
        "expected_tool": expected_tool,
        "requires_confirmation": requires_confirmation,
        "turn_type": turn_type,
        "tools": json.dumps([public_tool_schema(n) for n in sorted(tool_subset)], ensure_ascii=False),
        "messages": messages,
        "tool_calls_json": json.dumps(tool_calls, ensure_ascii=False),
        "user_prompt": user_text,
        "needs_native_review": True,
    }


def add_single(
    rows: list[dict[str, Any]],
    *,
    register: str,
    tool: str,
    user_text: str,
    args: dict[str, Any],
    rng: random.Random,
    memory_facts: list[str] | None = None,
    recent_actions: list[str] | None = None,
    tool_result_text: str | None = None,
    final_assistant_text: str | None = None,
    turn_type: str = "single_turn",
) -> None:
    rows.append(
        build_example(
            register=register,
            expected_tool=tool,
            user_text=user_text,
            tool_calls=[{"name": tool, "arguments": args}],
            rng=rng,
            memory_facts=memory_facts,
            recent_actions=recent_actions,
            tool_result_text=tool_result_text,
            final_assistant_text=final_assistant_text,
            turn_type=turn_type,
        )
    )


def generate_all(rng: random.Random) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    # ==================================================================
    # 1. create_note (~260)
    # ==================================================================
    note_titles_bodies = [
        ("Akatale", "Gula {g1}, {g2} ne {g3}", "Market list", "Buy {eg1}, {eg2} and {eg3}"),
        ("Ensisinkano e {p}", "Sisinkana {c} e {p} ku mulimu", "{p} meeting", "Meet {c} in {p} for work"),
        ("Rent ya {p}", "Sasula rent ya {amt} UGX ku nnaku 5", "Rent", "Pay {amt} UGX rent by the 5th"),
        ("Yaka", "Omuwendo gwa meter ya yaka: 04238{num}", "Yaka meter", "Yaka meter number 04238{num}"),
        ("Okusoma", "Soma essuula ku {subj} nga week eno tennaggwa", "Study notes", "Revise {subj} before Friday"),
        ("Ddwaliro e {p}", "Kima eddagala lya {c} e {p}", "Clinic", "Pick {c}'s medicine from {p}"),
        ("Olugendo lw'e {p}", "Tugenda e {p} ne {c} ku wiikendi", "{p} trip", "Travel to {p} with {c} this weekend"),
        ("Pulojekiti", "Kola testing ya {subj} ne {c}", "Project", "Complete {subj} testing with {c}"),
        ("Ebisale", "Sasula school fees za {amt} UGX ku {bank}", "School fees", "Pay {amt} UGX fees at {bank}"),
        ("Boda y'e {p}", "Ennamba ya boda y'e {p}: {phone}", "Boda rider", "{p} boda contact {phone}"),
        ("Wi-Fi y'e {p}", "Password ya Wi-Fi eri {p}2026!", "Wi-Fi", "Wi-Fi password at {p}: {p}2026!"),
        ("Bajeti", "Tereka {amt} UGX buli mwezi ku {bank}", "Budget", "Save {amt} UGX monthly in {bank}"),
    ]
    subjects = ["Python", "Kotlin", "Physics", "Chemistry", "Calculus", "Networks", "Databases", "Biology", "Economics", "Electronics", "AI", "Rust", "History", "Accounting"]
    banks = ["Stanbic", "Centenary", "Absa", "DFCU", "Equity", "PostBank"]
    amounts = ["50,000", "100,000", "150,000", "250,000", "350,000", "450,000", "600,000", "800,000", "1,200,000"]
    lug_note_fmts = [
        "Kola note erina omutwe '{t}' ng'egamba: {b}.",
        "Wandiika ekiwandiiko ku '{t}': {b}.",
        "Tereka kino mu notes zange, omutwe '{t}': {b}.",
        "Nnyamba okole note ya '{t}': {b}.",
        "Mpandiikira note: {b}.",
        "Tereka ekiwandiiko kino: {b}.",
    ]
    luglish_note_fmts = [
        "Save note ya '{t}': {b}.",
        "Nkolera note called '{t}' egamba nti {b}.",
        "Wandiika note ku '{t}': {b}.",
        "Create a note '{t}' — {b}.",
        "Save kino mu notes zange: {b}.",
        "Boss, nteerawo note: {b}.",
    ]
    for i in range(130):
        lt_t, lb_t, et_t, eb_t = note_titles_bodies[i % len(note_titles_bodies)]
        g1, eg1 = GROCERIES_LUG[i % len(GROCERIES_LUG)]
        g2, eg2 = GROCERIES_LUG[(i + 5) % len(GROCERIES_LUG)]
        g3, eg3 = GROCERIES_LUG[(i + 11) % len(GROCERIES_LUG)]
        ctx = {
            "g1": g1, "g2": g2, "g3": g3, "eg1": eg1, "eg2": eg2, "eg3": eg3,
            "p": PLACES[i % len(PLACES)], "c": CONTACTS[i % len(CONTACTS)],
            "amt": amounts[i % len(amounts)], "num": f"{100000 + i * 137}",
            "subj": subjects[i % len(subjects)], "bank": banks[i % len(banks)],
            "phone": UG_NUMBERS[i % len(UG_NUMBERS)],
        }
        lt, lb = lt_t.format(**ctx), lb_t.format(**ctx)
        et, eb = et_t.format(**ctx), eb_t.format(**ctx)
        lf = lug_note_fmts[i % len(lug_note_fmts)]
        add_single(
            rows, register="luganda", tool="create_note",
            user_text=lf.format(t=lt, b=lb),
            args={"title": lt, "body": lb} if "{t}" in lf else {"body": lb},
            rng=rng,
            tool_result_text="Tool create_note: Note saved.",
            final_assistant_text=f"Nterese ekiwandiiko kyo ku '{lt}'." if "{t}" in lf else "Nterese ekiwandiiko kyo.",
        )
        ef = luglish_note_fmts[i % len(luglish_note_fmts)]
        use_en = i % 2 == 0
        t2, b2 = (et, eb) if use_en else (lt, lb)
        add_single(
            rows, register="luglish", tool="create_note",
            user_text=ef.format(t=t2, b=b2),
            args={"title": t2, "body": b2} if "{t}" in ef else {"body": b2},
            rng=rng,
            tool_result_text="Tool create_note: Note saved.",
            final_assistant_text=f"Note yo ku '{t2}' nterese." if "{t}" in ef else "Note yo nterese.",
        )

    # ==================================================================
    # 2. edit_note (~220, multi-turn with Recent actions)
    # ==================================================================
    edit_lug_fmts = [
        "Kyusa ekiwandiiko #{id} kigambe: {b}.",
        "Longosa note #{id} efuuke '{b}'.",
        "Tereeza note #{id} eya {t} ebeere '{b}'.",
        "Nnyamba okyuse note #{id}: {b}.",
    ]
    edit_luglish_fmts = [
        "Update note #{id} efuuke '{b}'.",
        "Edit note #{id} ya {t}: {b}.",
        "Change note #{id} body efuuke '{b}'.",
        "Modify note #{id} kigambe '{b}'.",
    ]
    for i in range(110):
        nid = (i % 25) + 1
        p = PLACES[i % len(PLACES)]
        c = CONTACTS[i % len(CONTACTS)]
        g1, eg1 = GROCERIES_LUG[i % len(GROCERIES_LUG)]
        g2, eg2 = GROCERIES_LUG[(i + 3) % len(GROCERIES_LUG)]
        amt = amounts[i % len(amounts)]
        t_lug, b_lug = f"Akatale {p}", f"Gula {g1} ne {g2} e {p}"
        t_eng, b_eng = f"{p} plan", f"Meet {c} in {p}, budget {amt} UGX"
        if i % 2 == 1:
            t_lug, b_lug = f"Ensisinkano ne {c}", f"Sisinkana {c} e {p}, bajeti {amt} UGX"
            t_eng, b_eng = f"Market {p}", f"Buy {eg1} and {eg2} in {p}"
        add_single(
            rows, register="luganda", tool="edit_note",
            user_text=edit_lug_fmts[i % len(edit_lug_fmts)].format(id=nid, t=t_lug, b=b_lug),
            args={"id": nid, "title": t_lug, "body": b_lug},
            rng=rng,
            recent_actions=[f"Note #{nid}: {t_lug}"],
            tool_result_text="Tool edit_note: Note updated.",
            final_assistant_text=f"Nkyusizza ekiwandiiko #{nid}.",
            turn_type="multi_turn",
        )
        add_single(
            rows, register="luglish", tool="edit_note",
            user_text=edit_luglish_fmts[i % len(edit_luglish_fmts)].format(id=nid, t=t_eng, b=b_eng),
            args={"id": nid, "title": t_eng, "body": b_eng},
            rng=rng,
            recent_actions=[f"Note #{nid}: {t_eng}"],
            tool_result_text="Tool edit_note: Note updated.",
            final_assistant_text=f"Note #{nid} ngyuuzizza.",
            turn_type="multi_turn",
        )

    # ==================================================================
    # 3. search_notes (~220)
    # ==================================================================
    search_topics = (
        PLACES[:20] + subjects + banks + [g[0] for g in GROCERIES_LUG[:15]]
        + ["yaka", "rent", "Wi-Fi", "boda", "school fees", "Carthigan", "Ramesses",
           "mmotoka", "bajeti", "ddwaliro", "passport", "password", "invoice",
           "receipt", "flight", "wedding", "emmere", "ebitabo", "fuel", "mechanic",
           "doctor", "church", "gym", "salary", "mobile money", "MTN", "Airtel",
           "tax", "landlord", "pharmacy", "timetable", "exam", "meeting", "grocery",
           "solar", "battery", "router", "laptop", "printer", "camera", "visa",
           "hotel", "bus", "ticket", "insurance", "loan", "sacco", "farm", "coffee",
           "maize", "cement", "iron sheets", "plumber", "electrician", "tailor", "salon"]
    )
    lug_search_fmts = [
        "Noonya mu notes zange ekigambo '{q}'.",
        "Kebera mu biwandiiko byange byonna ebirimu '{q}'.",
        "Laba oba nnina note ekwata ku {q}.",
        "Nfunira byonna bye nnawandiika ku {q}.",
        "Noonya ekiwandiiko kyange ku {q}.",
    ]
    luglish_search_fmts = [
        "Search mu notes zange '{q}'.",
        "Find notes zange ezikwata ku {q}.",
        "Check mu notes oba nnina anything ku {q}.",
        "Look up '{q}' mu notes zange.",
        "Nfunira note ya {q}.",
    ]
    for i, q in enumerate(search_topics[:115]):
        add_single(
            rows, register="luganda", tool="search_notes",
            user_text=lug_search_fmts[i % len(lug_search_fmts)].format(q=q),
            args={"query": q},
            rng=rng,
            tool_result_text=f"Tool search_notes: Note #1: {q} — matching entry",
            final_assistant_text=f"Nfunye ekiwandiiko ekikwata ku '{q}' mu notes zo.",
        )
        add_single(
            rows, register="luglish", tool="search_notes",
            user_text=luglish_search_fmts[i % len(luglish_search_fmts)].format(q=q),
            args={"query": q},
            rng=rng,
            tool_result_text=f"Tool search_notes: Note #1: {q} — matching entry",
            final_assistant_text=f"Nfunye note ekwata ku '{q}'.",
        )

    # ==================================================================
    # 4. add_todo (~260)
    # ==================================================================
    lug_todo_fmts = [
        "Gatta '{x}' ku lukalala lw'ebintu by'okukola.",
        "Nteerawo to-do: {x}.",
        "Wandiika mu to-dos zange: {x}.",
        "Teeka '{x}' ku lukalala lw'emirimu gyange.",
        "Nnyamba ogatte '{x}' ku lukalala lwange.",
    ]
    luglish_todo_fmts = [
        "Add '{x}' ku to-do list yange.",
        "Gatta '{x}' mu to-dos zange.",
        "Teeka '{x}' ku list y'ebintu by'okukola.",
        "Put '{x}' on my to-do list.",
        "Boss, add to-do: {x}.",
    ]
    expanded_todos: list[tuple[str, str]] = list(TASKS_PAIR)
    for i in range(90):
        g, eg = GROCERIES_LUG[i % len(GROCERIES_LUG)]
        p = PLACES[i % len(PLACES)]
        c = CONTACTS[i % len(CONTACTS)]
        if i % 3 == 0:
            expanded_todos.append((f"Gula {g} e {p}", f"Buy {eg} in {p}"))
        elif i % 3 == 1:
            expanded_todos.append((f"Kubira {c} essimu ku mulimu", f"Call {c} about work"))
        else:
            expanded_todos.append((f"Genda e {p} okulaba {c}", f"Visit {c} in {p}"))
    for i, (lx, ex) in enumerate(expanded_todos[:130]):
        add_single(
            rows, register="luganda", tool="add_todo",
            user_text=lug_todo_fmts[i % len(lug_todo_fmts)].format(x=lx),
            args={"text": lx},
            rng=rng,
            tool_result_text="Tool add_todo: To-do added.",
            final_assistant_text=f"Ngasse '{lx}' ku lukalala lwo.",
        )
        chosen = ex if i % 2 == 0 else lx
        add_single(
            rows, register="luglish", tool="add_todo",
            user_text=luglish_todo_fmts[i % len(luglish_todo_fmts)].format(x=chosen),
            args={"text": chosen},
            rng=rng,
            tool_result_text="Tool add_todo: To-do added.",
            final_assistant_text=f"Ngasse '{chosen}' ku to-do list yo.",
        )

    # ==================================================================
    # 5. complete_todo (~220, multi-turn)
    # ==================================================================
    comp_lug_fmts = [
        "Mmalirizza to-do #{id} ({t}), gyeko.",
        "Lamba to-do #{id} nti ewedde.",
        "Ggyako ekintu #{id} ku lukalala, mmaze okukola '{t}'.",
        "Ekintu #{id} ku lukalala kiwedde, kilambe.",
        "Nkoze to-do #{id} ({t}), gimalirize.",
    ]
    comp_luglish_fmts = [
        "Mark to-do #{id} ({t}) nga done.",
        "Mmalirizza to-do #{id}, complete it.",
        "Tick to-do #{id} ({t}), nkikoze.",
        "Check off to-do #{id} ku list yange.",
        "Done na to-do #{id} ({t}), mark complete.",
    ]
    for i in range(110):
        tid = (i % 40) + 1
        lx, ex = expanded_todos[i % len(expanded_todos)]
        add_single(
            rows, register="luganda", tool="complete_todo",
            user_text=comp_lug_fmts[i % len(comp_lug_fmts)].format(id=tid, t=lx),
            args={"id": tid},
            rng=rng,
            recent_actions=[f"To-do #{tid}: {lx}"],
            tool_result_text="Tool complete_todo: To-do completed.",
            final_assistant_text=f"Nnambye to-do #{tid} nti ewedde.",
            turn_type="multi_turn",
        )
        add_single(
            rows, register="luglish", tool="complete_todo",
            user_text=comp_luglish_fmts[i % len(comp_luglish_fmts)].format(id=tid, t=ex),
            args={"id": tid},
            rng=rng,
            recent_actions=[f"To-do #{tid}: {ex}"],
            tool_result_text="Tool complete_todo: To-do completed.",
            final_assistant_text=f"To-do #{tid} ngyambye nga done.",
            turn_type="multi_turn",
        )

    # ==================================================================
    # 6. list_todos (~160)
    # ==================================================================
    list_prefixes_lug = [
        "Ndaga", "Nsomera", "Kebera", "Mbuulira", "Nnyamba ndabe",
        "Ggulawo", "Laga", "Mpummuliza", "Laba", "Osobola okundaga",
    ]
    list_suffixes_lug = [
        "olukalala lw'ebintu byange by'okukola.",
        "to-dos zange zonna.",
        "ebintu bye nnina okukola leero.",
        "emirimu gyange egitannaggwa.",
        "byonna ebiri ku lukalala lwange.",
        "ebyo bye nteekwa okukola wiiki eno.",
        "olukalala lw'emirimu gyange gyonna.",
        "to-dos zange ezikyaliwo.",
    ]
    for p in list_prefixes_lug:
        for s in list_suffixes_lug:
            add_single(
                rows, register="luganda", tool="list_todos",
                user_text=f"{p} {s}",
                args={},
                rng=rng,
                tool_result_text="Tool list_todos: To-do #1 (open): Gula amata\nTo-do #2 (open): Sasula yaka",
                final_assistant_text="Ku lukalala lwo kuliko: 1) Gula amata, 2) Sasula yaka.",
            )
    list_prefixes_luglish = [
        "Show me", "List", "Check", "Open", "Read", "Ndaga", "Nsomera", "Can you list", "Boss, show", "Please check",
    ]
    list_suffixes_luglish = [
        "to-do list yange.", "to-dos zange zonna.", "my to-do list leero.",
        "to-dos zange ezitannaggwa.", "what is on my to-do list.", "list yange y'ebintu by'okukola.",
        "my pending to-dos.", "to-dos zange kati.",
    ]
    for p in list_prefixes_luglish:
        for s in list_suffixes_luglish:
            add_single(
                rows, register="luglish", tool="list_todos",
                user_text=f"{p} {s}",
                args={},
                rng=rng,
                tool_result_text="Tool list_todos: To-do #1 (open): Buy milk\nTo-do #2 (open): Pay yaka",
                final_assistant_text="Ku to-do list yo kuliko: 1) Buy milk, 2) Pay yaka.",
            )

    # ==================================================================
    # 7. remember_fact (~240)
    # ==================================================================
    fact_pairs: list[tuple[str, str]] = []
    relations = [
        ("ye mukyala wange", "is my wife"), ("ye mwami wange", "is my husband"),
        ("ye muto wange", "is my younger sibling"), ("ye mukwano gwange", "is my best friend"),
        ("ye dokita wange", "is my doctor"), ("ye mukama wange ku mulimu", "is my boss"),
        ("ye landlord wange", "is my landlord"), ("ye makanika wange", "is my mechanic"),
    ]
    for i in range(120):
        c = CONTACTS[i % len(CONTACTS)]
        p = PLACES[i % len(PLACES)]
        b = banks[i % len(banks)]
        s = subjects[i % len(subjects)]
        g, eg = GROCERIES_LUG[i % len(GROCERIES_LUG)]
        mode = i % 6
        if mode == 0:
            rl, re_ = relations[i % len(relations)]
            fact_pairs.append((f"{c} {rl}", f"{c} {re_}"))
        elif mode == 1:
            fact_pairs.append((f"Mbeera e {p}", f"I live in {p}"))
        elif mode == 2:
            fact_pairs.append((f"Bbanka yange eri {b}", f"My bank is {b}"))
        elif mode == 3:
            fact_pairs.append((f"Nsoma {s} e {p}", f"I study {s} in {p}"))
        elif mode == 4:
            fact_pairs.append((f"Njagala nnyo okulya {g}", f"I love eating {eg}"))
        else:
            fact_pairs.append((f"Ennamba ya {c} eri {UG_NUMBERS[i % len(UG_NUMBERS)]}", f"{c}'s number is {UG_NUMBERS[i % len(UG_NUMBERS)]}"))

    rem_lug_fmts = ["Jjukira nti {f}.", "Tereka mu magezi go nti {f}.", "Totwala kwerabira nti {f}.", "Nnyamba ojjukire: {f}."]
    rem_luglish_fmts = ["Remember nti {f}.", "Jjukira this: {f}.", "Save mu memory yo nti {f}.", "Don't forget nti {f}."]
    for i, (lf, ef) in enumerate(fact_pairs):
        add_single(
            rows, register="luganda", tool="remember_fact",
            user_text=rem_lug_fmts[i % len(rem_lug_fmts)].format(f=lf),
            args={"text": lf},
            rng=rng,
            tool_result_text="Tool remember_fact: Remembered.",
            final_assistant_text=f"Nnaakijjukira: {lf}.",
        )
        chosen = ef if i % 2 == 0 else lf
        add_single(
            rows, register="luglish", tool="remember_fact",
            user_text=rem_luglish_fmts[i % len(rem_luglish_fmts)].format(f=chosen),
            args={"text": chosen},
            rng=rng,
            tool_result_text="Tool remember_fact: Remembered.",
            final_assistant_text=f"Kiterese mu memory: {chosen}.",
        )

    # ==================================================================
    # 8. forget_fact (~220, multi-turn)
    # ==================================================================
    for i in range(110):
        fid = (i % 30) + 1
        lf, ef = fact_pairs[i % len(fact_pairs)]
        by_id = i % 2 == 0
        lug_opts = [
            f"Werabire ekigambo #{fid} mu memory ({lf}).",
            f"Ggyamu fact #{fid} mu bijjukizo byo.",
        ] if by_id else [
            f"Ggyamu mu magezi go nti {lf}.",
            f"Werabire kino: {lf}.",
        ]
        luglish_opts = [
            f"Forget fact #{fid} ({ef}).",
            f"Delete fact #{fid} mu memory yo.",
        ] if by_id else [
            f"Forget nti {ef}.",
            f"Remove mu memory yo: {ef}.",
        ]
        add_single(
            rows, register="luganda", tool="forget_fact",
            user_text=lug_opts[i % 2],
            args={"id": fid} if by_id else {"text": lf},
            rng=rng,
            memory_facts=[f"Fact #{fid}: {lf}"],
            tool_result_text="Tool forget_fact: Forgot.",
            final_assistant_text="Nkiggyeemu mu bijjukizo byange.",
            turn_type="multi_turn",
        )
        add_single(
            rows, register="luglish", tool="forget_fact",
            user_text=luglish_opts[i % 2],
            args={"id": fid} if by_id else {"text": ef},
            rng=rng,
            memory_facts=[f"Fact #{fid}: {ef}"],
            tool_result_text="Tool forget_fact: Forgot.",
            final_assistant_text="Nkiggyeemu mu memory.",
            turn_type="multi_turn",
        )

    # ==================================================================
    # 9. set_alarm (~260 — East African Luganda clock + Luglish Western clock)
    # ==================================================================
    alarm_labels_l = [
        "Zuukuka ku mulimu", "Okusaba okw'enkya", "Okunywa eddagala", "Okugenda ku ssomero",
        "Okutandika okusoma", "Okugenda e Entebbe", "Okugenda ku gym", "Okufumba ekyenkya",
        "Okugenda ku katale", "Okukuba maama essimu", "",
    ]
    alarm_labels_e = [
        "Wake up", "Gym", "Work", "Medicine", "Standup", "Study", "Church",
        "Airport", "Call mum", "Breakfast", "",
    ]
    lug_alarm_fmts = [
        "Nteerawo alarm ku {tm} eya '{lbl}'.",
        "Teekawo alarm ku {tm} okunzuukusa: {lbl}.",
        "Nnyamba onteerewo alarm ku {tm} ya '{lbl}'.",
    ]
    lug_alarm_nolbl = [
        "Nteerawo alarm ku {tm}.",
        "Teekawo alarm ku {tm} onzuukuse.",
        "Nnyamba onteerewo alarm ku {tm}.",
        "Nzuukusa ku {tm} ne alarm.",
    ]
    luglish_alarm_fmts = [
        "Nteerawo alarm ku {tm} ya {lbl}.",
        "Set alarm ku {tm} for {lbl}.",
        "Wake me up ku {tm} — {lbl}.",
    ]
    luglish_alarm_nolbl = [
        "Set alarm ku {tm}.",
        "Nteerawo alarm ku {tm}.",
        "Wake me up ku {tm} please.",
        "Put an alarm ku {tm}.",
    ]
    for i in range(130):
        ltm, h, m = LUGANDA_TIMES[i % len(LUGANDA_TIMES)]
        lbl = alarm_labels_l[i % len(alarm_labels_l)]
        if lbl:
            txt = lug_alarm_fmts[i % len(lug_alarm_fmts)].format(tm=ltm, lbl=lbl)
            args_a: dict[str, Any] = {"hour": h, "minute": m, "message": lbl}
        else:
            txt = lug_alarm_nolbl[i % len(lug_alarm_nolbl)].format(tm=ltm)
            args_a = {"hour": h, "minute": m}
        add_single(rows, register="luganda", tool="set_alarm", user_text=txt, args=args_a, rng=rng)

        etm, eh, em = LUGLISH_TIMES[i % len(LUGLISH_TIMES)]
        elbl = alarm_labels_e[i % len(alarm_labels_e)]
        if elbl:
            etxt = luglish_alarm_fmts[i % len(luglish_alarm_fmts)].format(tm=etm, lbl=elbl)
            eargs: dict[str, Any] = {"hour": eh, "minute": em, "message": elbl}
        else:
            etxt = luglish_alarm_nolbl[i % len(luglish_alarm_nolbl)].format(tm=etm)
            eargs = {"hour": eh, "minute": em}
        add_single(rows, register="luglish", tool="set_alarm", user_text=etxt, args=eargs, rng=rng)

    # ==================================================================
    # 10. set_timer (~220)
    # ==================================================================
    timer_durs = [
        (1, "eddakiika emu", "1 minute"), (2, "eddakiika bbiri", "2 minutes"),
        (3, "eddakiika ssatu", "3 minutes"), (4, "eddakiika nnya", "4 minutes"),
        (5, "eddakiika ttaano", "5 minutes"), (7, "eddakiika musanvu", "7 minutes"),
        (8, "eddakiika munaana", "8 minutes"), (10, "eddakiika kkumi", "10 minutes"),
        (12, "eddakiika kkumi na bbiri", "12 minutes"), (15, "eddakiika kkumi na ttaano", "15 minutes"),
        (18, "eddakiika kkumi na munaana", "18 minutes"), (20, "eddakiika abiri", "20 minutes"),
        (25, "eddakiika abiri mu ttaano", "25 minutes"), (30, "eddakiika asatu", "30 minutes"),
        (35, "eddakiika asatu mu ttaano", "35 minutes"), (40, "eddakiika ana", "40 minutes"),
        (45, "eddakiika ana mu ttaano", "45 minutes"), (50, "eddakiika ataano", "50 minutes"),
        (60, "essaawa emu", "60 minutes"), (90, "essaawa emu n'ekitundu", "90 minutes"),
    ]
    timer_labels_l = ["Caayi", "Matooke", "Omuceere", "Ebijanjaalo", "Amagi", "Kaawa", "Okusoma", "Okuwummula", "Emmere", "Amazzi", ""]
    timer_labels_e = ["Tea", "Matooke", "Rice", "Beans", "Eggs", "Coffee", "Pomodoro", "Rest", "Workout", "Pasta", ""]
    for i in range(100):
        mins, ld, ed = timer_durs[i % len(timer_durs)]
        ll = timer_labels_l[(i // 2) % len(timer_labels_l)]
        el = timer_labels_e[(i // 2) % len(timer_labels_e)]
        l_pref = ["Tandika timer ya", "Nteerawo timer ya", "Teekawo timer ya", "Nnyamba otandike timer ya"][i % 4]
        e_pref = ["Set timer ya", "Start timer ya", "Put a timer for", "Run timer ya"][i % 4]
        if ll:
            add_single(rows, register="luganda", tool="set_timer", user_text=f"{l_pref} {ld} eya {ll}.", args={"minutes": mins, "message": ll}, rng=rng)
        else:
            add_single(rows, register="luganda", tool="set_timer", user_text=f"{l_pref} {ld}.", args={"minutes": mins}, rng=rng)
        if el:
            add_single(rows, register="luglish", tool="set_timer", user_text=f"{e_pref} {ed} for {el}.", args={"minutes": mins, "message": el}, rng=rng)
        else:
            add_single(rows, register="luglish", tool="set_timer", user_text=f"{e_pref} {ed}.", args={"minutes": mins}, rng=rng)
    sec_list = [15, 20, 30, 40, 45, 50, 60, 75, 90, 120]
    for i, s in enumerate(sec_list):
        add_single(rows, register="luganda", tool="set_timer", user_text=f"Nteerawo timer ya butikitiki {s}.", args={"length_seconds": s}, rng=rng)
        add_single(rows, register="luglish", tool="set_timer", user_text=f"Start timer ya {s} seconds.", args={"length_seconds": s}, rng=rng)

    # ==================================================================
    # 11. create_reminder (~260)
    # ==================================================================
    for i in range(130):
        ltask, etask = expanded_todos[i % len(expanded_todos)]
        if i % 3 == 0:
            in_m = [10, 15, 20, 25, 30, 40, 45, 60, 75, 90, 120][i % 11]
            l_p = [
                f"Nzijukiza mu ddakiika {in_m} okukola kino: {ltask}.",
                f"Nnyamba onzijukize oluvannyuma lw'eddakiika {in_m}: {ltask}.",
            ][i % 2]
            e_p = [
                f"Remind me in {in_m} minutes: {etask}.",
                f"Nzijukiza in {in_m} mins okukola {etask}.",
            ][i % 2]
            add_single(rows, register="luganda", tool="create_reminder", user_text=l_p, args={"title": ltask, "in_minutes": in_m}, rng=rng)
            add_single(rows, register="luglish", tool="create_reminder", user_text=e_p, args={"title": etask, "in_minutes": in_m}, rng=rng)
        else:
            lday, norm_day = DAYS_LUGANDA[i % len(DAYS_LUGANDA)]
            ltm, h, m = LUGANDA_TIMES[i % len(LUGANDA_TIMES)]
            add_single(
                rows, register="luganda", tool="create_reminder",
                user_text=f"Nzijukiza {lday} ku {ltm}: {ltask}.",
                args={"title": ltask, "date": norm_day, "time": f"{h:02d}:{m:02d}"},
                rng=rng,
            )
            eday, eday_norm = DAYS_LUGLISH[i % len(DAYS_LUGLISH)]
            etm, eh, em = LUGLISH_TIMES[i % len(LUGLISH_TIMES)]
            add_single(
                rows, register="luglish", tool="create_reminder",
                user_text=f"Nteerawo reminder {eday} ku {etm} ya {etask}.",
                args={"title": etask, "date": eday_norm, "time": f"{eh:02d}:{em:02d}"},
                rng=rng,
            )

    # ==================================================================
    # 12. update_reminder (~220, multi-turn)
    # ==================================================================
    for i in range(110):
        rid = (i % 35) + 1
        ltask, etask = expanded_todos[i % len(expanded_todos)]
        recent = [f"Reminder #{rid}: {ltask} — Tomorrow, 9:00 AM"]
        if i % 3 == 0:
            l_p = [f"Sazaamu ekijjukizo #{rid} ({ltask}).", f"Ggyako reminder #{rid} eya {ltask}."][i % 2]
            e_p = [f"Cancel reminder #{rid} ({etask}).", f"Delete reminder #{rid} please."][i % 2]
            add_single(rows, register="luganda", tool="update_reminder", user_text=l_p, args={"id": rid, "cancel": True}, rng=rng, recent_actions=recent, turn_type="multi_turn")
            add_single(rows, register="luglish", tool="update_reminder", user_text=e_p, args={"id": rid, "cancel": True}, rng=rng, recent_actions=recent, turn_type="multi_turn")
        elif i % 3 == 1:
            ltm, h, m = LUGANDA_TIMES[(i + 4) % len(LUGANDA_TIMES)]
            etm, eh, em = LUGLISH_TIMES[(i + 4) % len(LUGLISH_TIMES)]
            add_single(rows, register="luganda", tool="update_reminder", user_text=f"Kyusa ekijjukizo #{rid} kidde ku {ltm}.", args={"id": rid, "time": f"{h:02d}:{m:02d}"}, rng=rng, recent_actions=recent, turn_type="multi_turn")
            add_single(rows, register="luglish", tool="update_reminder", user_text=f"Move reminder #{rid} edde ku {etm}.", args={"id": rid, "time": f"{eh:02d}:{em:02d}"}, rng=rng, recent_actions=recent, turn_type="multi_turn")
        else:
            lday, norm_day = DAYS_LUGANDA[(i + 2) % len(DAYS_LUGANDA)]
            ltm, h, m = LUGANDA_TIMES[(i + 7) % len(LUGANDA_TIMES)]
            eday, eday_norm = DAYS_LUGLISH[(i + 2) % len(DAYS_LUGLISH)]
            etm, eh, em = LUGLISH_TIMES[(i + 7) % len(LUGLISH_TIMES)]
            add_single(rows, register="luganda", tool="update_reminder", user_text=f"Zza ekijjukizo #{rid} {lday} ku {ltm}.", args={"id": rid, "date": norm_day, "time": f"{h:02d}:{m:02d}"}, rng=rng, recent_actions=recent, turn_type="multi_turn")
            add_single(rows, register="luglish", tool="update_reminder", user_text=f"Reschedule reminder #{rid} to {eday} ku {etm}.", args={"id": rid, "date": eday_norm, "time": f"{eh:02d}:{em:02d}"}, rng=rng, recent_actions=recent, turn_type="multi_turn")

    # ==================================================================
    # 13. add_calendar_event (~220)
    # ==================================================================
    for i in range(110):
        lt, et, dur = EVENTS_PAIR[i % len(EVENTS_PAIR)]
        c = CONTACTS[i % len(CONTACTS)]
        p = PLACES[i % len(PLACES)]
        if i >= len(EVENTS_PAIR):
            lt = f"{lt} ne {c}" if i % 2 == 0 else f"{lt} e {p}"
            et = f"{et} with {c}" if i % 2 == 0 else f"{et} in {p}"
        lday, norm_day = DAYS_LUGANDA[i % len(DAYS_LUGANDA)]
        ltm, h, m = LUGANDA_TIMES[(i + 3) % len(LUGANDA_TIMES)]
        add_single(
            rows, register="luganda", tool="add_calendar_event",
            user_text=f"Gatta '{lt}' ku kalenda {lday} ku {ltm} okumala eddakiika {dur}.",
            args={"title": lt, "date": norm_day, "time": f"{h:02d}:{m:02d}", "duration_minutes": dur},
            rng=rng,
        )
        eday, eday_norm = DAYS_LUGLISH[i % len(DAYS_LUGLISH)]
        etm, eh, em = LUGLISH_TIMES[(i + 3) % len(LUGLISH_TIMES)]
        add_single(
            rows, register="luglish", tool="add_calendar_event",
            user_text=f"Add '{et}' ku calendar {eday} ku {etm} for {dur} mins.",
            args={"title": et, "date": eday_norm, "time": f"{eh:02d}:{em:02d}", "duration_minutes": dur},
            rng=rng,
        )

    # ==================================================================
    # 14. toggle_flashlight (~180)
    # ==================================================================
    fl_on_l_starts = ["Ssaako", "Kuma", "Nnyamba ossaako", "Nnyamba okume", "Teekako", "Ggulawo", "Nsaako", "Kuma kati", "Ssaako mangu"]
    fl_on_l_ends = ["ttooci.", "ettaala y'essimu.", "ekitangaala ky'essimu.", "ttooci, ekizikiza kingi.", "ttooci ndabe wansi.", "ettaala y'essimu kati.", "ttooci yange.", "ttooci wano wazaaye enzikiza.", "ettaala ndabe kkubo.", "ttooci, amasannyalaze gagenze."]
    fl_off_l_starts = ["Ggyako", "Zikiza", "Nnyamba oggyeko", "Nnyamba ozikize", "Komya", "Zikiza kati", "Ggyako mangu", "Ttooci", "Ettaala y'essimu"]
    fl_off_l_ends = ["ttooci.", "ettaala y'essimu.", "ekitangaala ky'essimu.", "ttooci, mmaze.", "ttooci kati.", "ettaala, amasannyalaze gazze.", "ttooci yange.", "giggyeko.", "gizikize.", "ekome awo."]
    for i in range(45):
        s = fl_on_l_starts[i % len(fl_on_l_starts)]
        e = fl_on_l_ends[(i + i // len(fl_on_l_starts)) % len(fl_on_l_ends)]
        add_single(rows, register="luganda", tool="toggle_flashlight", user_text=f"{s} {e}", args={"on": True}, rng=rng)
    for i in range(45):
        s = fl_off_l_starts[i % len(fl_off_l_starts)]
        e = fl_off_l_ends[(i + i // len(fl_off_l_starts)) % len(fl_off_l_ends)]
        if s in ("Ttooci", "Ettaala y'essimu"):
            txt = f"{s} {fl_off_l_ends[7 + (i % 3)]}"
        else:
            txt = f"{s} {fl_off_l_ends[i % 7]}"
        add_single(rows, register="luganda", tool="toggle_flashlight", user_text=txt, args={"on": False}, rng=rng)

    fl_on_e = [
        "Ssaako torch", "Turn on torch", "Ssaako flashlight", "Switch on flashlight",
        "Put on torch", "Kuma torch", "On torch", "Turn on the phone light", "Enable flashlight",
    ]
    fl_on_e_tail = ["please.", "kati.", ", ekizikiza kingi.", "ndabe wansi.", ", yaka evuddeko.", "quickly."]
    fl_off_e = [
        "Ggyako torch", "Turn off torch", "Ggyako flashlight", "Switch off flashlight",
        "Put off torch", "Zikiza torch", "Off torch", "Turn off the phone light", "Disable flashlight",
    ]
    fl_off_e_tail = ["please.", "kati.", ", mmaze.", ", power is back.", "now.", "already."]
    for i in range(45):
        txt = f"{fl_on_e[i % len(fl_on_e)]} {fl_on_e_tail[(i // len(fl_on_e)) % len(fl_on_e_tail)]}"
        add_single(rows, register="luglish", tool="toggle_flashlight", user_text=txt, args={"on": True}, rng=rng)
        txt2 = f"{fl_off_e[i % len(fl_off_e)]} {fl_off_e_tail[(i // len(fl_off_e)) % len(fl_off_e_tail)]}"
        add_single(rows, register="luglish", tool="toggle_flashlight", user_text=txt2, args={"on": False}, rng=rng)

    # ==================================================================
    # 15. open_app (~220)
    # ==================================================================
    lug_app_fmts = [
        "Ggulawo {a}.",
        "Nzigulirawo pulogulaamu ya {a}.",
        "Tandika {a} kati.",
        "Nnyamba oggulewo {a}.",
        "Njagala okukozesa {a}, giggulewo.",
    ]
    luglish_app_fmts = [
        "Open {a}.",
        "Ggulawo app ya {a}.",
        "Launch {a} please.",
        "Start {a} kati.",
        "Boss, open {a}.",
    ]
    for i in range(132):
        app = APPS[i % len(APPS)]
        tmpl_idx = i // len(APPS)
        add_single(rows, register="luganda", tool="open_app", user_text=lug_app_fmts[tmpl_idx % len(lug_app_fmts)].format(a=app), args={"name": app}, rng=rng)
        add_single(rows, register="luglish", tool="open_app", user_text=luglish_app_fmts[tmpl_idx % len(luglish_app_fmts)].format(a=app), args={"name": app}, rng=rng)

    # ==================================================================
    # 16. open_settings (~180 — strictly wifi, bluetooth, location)
    # ==================================================================
    panel_variants = {
        "wifi": (
            [
                "Ggulawo settings za Wi-Fi.", "Nzigulirawo awali Wi-Fi nkole connection.",
                "Twala ku Wi-Fi settings kati.", "Njagala okukyusa Wi-Fi, ggulawo settings.",
                "Kebera Wi-Fi y'essimu yange.", "Nnyamba oggulewo Wi-Fi.",
                "Ndaga engeri y'okugenda mu Wi-Fi ku ssimu.", "Ggulawo ennyunga ya Wi-Fi.",
                "Nzigulirawo settings za Wi-Fi nkyuse network.", "Teekawo panel ya Wi-Fi.",
                "Njagala okuyunga ku Wi-Fi y'ewaka.", "Ggulawo Wi-Fi ndabe networks eziriwo.",
                "Nnyamba ontwale ku Wi-Fi settings.", "Genda mu Wi-Fi y'essimu.",
                "Kebera networks za Wi-Fi.", "Nzigulirawo Wi-Fi kati.",
                "Ggulawo okutegeka kwa Wi-Fi.", "Njagala okuggyako Wi-Fi, ggulawo settings.",
                "Ggulawo Wi-Fi settings zange.", "Twala ku panel ya Wi-Fi.",
                "Nnyamba ndabe Wi-Fi settings.", "Ggulawo Wi-Fi y'essimu.",
                "Genda awali Wi-Fi.", "Nzigulirawo awali okutegeka Wi-Fi.",
                "Njagala okutandika Wi-Fi, ggulawo settings.", "Ggulawo Wi-Fi mangu.",
                "Kebera Wi-Fi connections.", "Twala awali Wi-Fi ku ssimu.",
                "Nnyamba oggulewo panel ya Wi-Fi.", "Ggulawo settings z'omukutu gwa Wi-Fi.",
            ],
            [
                "Open Wi-Fi settings.", "Ggulawo Wi-Fi settings.", "Open settings za wifi.",
                "Go to wifi panel.", "Check Wi-Fi settings zange.", "Ggulawo awali Wi-Fi.",
                "Open wifi please.", "Launch wifi settings.", "Nnyamba open Wi-Fi panel.",
                "Show wifi settings.", "Take me to Wi-Fi settings.", "Ggulawo wifi nconnectinge.",
                "Open wifi menu.", "Switch wifi network, open settings.", "Check my Wi-Fi panel.",
                "Boss, open wifi settings.", "Go to Wi-Fi settings kati.", "Open phone wifi panel.",
                "Ggulawo wifi settings zange.", "Open wifi settings now.", "Let me see Wi-Fi settings.",
                "Open Wi-Fi config.", "Nzigulirawo wifi panel.", "Pull up Wi-Fi settings.",
                "Ggulawo wifi nkyuse network.", "Check wifi networks in settings.", "Open wireless settings.",
                "Go to Wi-Fi panel please.", "Open Wi-Fi quickly.", "Ggulawo settings za Wi-Fi kati.",
            ],
        ),
        "bluetooth": (
            [
                "Ggulawo settings za Bluetooth.", "Nzigulirawo Bluetooth nyunge earphones.",
                "Twala ku Bluetooth settings kati.", "Njagala okuyunga ku Bluetooth.",
                "Kebera Bluetooth y'essimu yange.", "Nnyamba oggulewo Bluetooth.",
                "Ggulawo Bluetooth ndabe ebikwataganye.", "Nzigulirawo awali Bluetooth.",
                "Teekawo panel ya Bluetooth.", "Njagala okuyunga speaker ku Bluetooth.",
                "Ggulawo Bluetooth mangu.", "Nnyamba ontwale ku Bluetooth settings.",
                "Genda mu Bluetooth y'essimu.", "Kebera ebikozesebwa ku Bluetooth.",
                "Nzigulirawo Bluetooth kati.", "Ggulawo okutegeka kwa Bluetooth.",
                "Njagala okuggyako Bluetooth, ggulawo settings.", "Ggulawo Bluetooth settings zange.",
                "Twala ku panel ya Bluetooth.", "Nnyamba ndabe Bluetooth settings.",
                "Ggulawo Bluetooth y'essimu.", "Genda awali Bluetooth.",
                "Nzigulirawo awali okutegeka Bluetooth.", "Njagala okutandika Bluetooth.",
                "Kebera Bluetooth connections.", "Twala awali Bluetooth ku ssimu.",
                "Nnyamba oggulewo panel ya Bluetooth.", "Ggulawo Bluetooth nyunge mmotoka.",
                "Nzigulirawo settings za Bluetooth nnyunge headset.", "Ggulawo settings z'ennyunga ya Bluetooth.",
            ],
            [
                "Open Bluetooth settings.", "Ggulawo Bluetooth settings.", "Open settings za bluetooth.",
                "Go to bluetooth panel.", "Check Bluetooth settings zange.", "Ggulawo awali Bluetooth.",
                "Open bluetooth please.", "Launch bluetooth settings.", "Nnyamba open Bluetooth panel.",
                "Show bluetooth settings.", "Take me to Bluetooth settings.", "Ggulawo bluetooth nconnectinge speaker.",
                "Open bluetooth menu.", "Pair earphones, open bluetooth settings.", "Check my Bluetooth panel.",
                "Boss, open bluetooth settings.", "Go to Bluetooth settings kati.", "Open phone bluetooth panel.",
                "Ggulawo bluetooth settings zange.", "Open bluetooth settings now.", "Let me see Bluetooth settings.",
                "Open Bluetooth config.", "Nzigulirawo bluetooth panel.", "Pull up Bluetooth settings.",
                "Ggulawo bluetooth nconnectinge car audio.", "Check paired devices in bluetooth settings.",
                "Go to Bluetooth panel please.", "Open Bluetooth quickly.", "Ggulawo settings za Bluetooth kati.",
                "Open Bluetooth to connect headphones.",
            ],
        ),
        "location": (
            [
                "Ggulawo settings za location.", "Nzigulirawo awali GPS.",
                "Twala ku location settings kati.", "Njagala okuteekako location ku ssimu.",
                "Kebera settings za GPS y'essimu.", "Nnyamba oggulewo location.",
                "Ggulawo GPS ndabe ekifo kyange.", "Nzigulirawo awali location.",
                "Teekawo panel ya location.", "Njagala okuggyako GPS, ggulawo settings.",
                "Ggulawo location mangu.", "Nnyamba ontwale ku location settings.",
                "Genda mu location y'essimu.", "Kebera location y'essimu yange.",
                "Nzigulirawo location kati.", "Ggulawo okutegeka kwa location.",
                "Ggulawo GPS settings zange.", "Twala ku panel ya location.",
                "Nnyamba ndabe location settings.", "Ggulawo location y'essimu.",
                "Genda awali GPS.", "Nzigulirawo awali okutegeka GPS.",
                "Njagala okutandika GPS, ggulawo settings.", "Kebera GPS settings.",
                "Twala awali location ku ssimu.", "Nnyamba oggulewo panel ya location.",
                "Ggulawo location services.", "Nzigulirawo settings za GPS zange.",
                "Ggulawo settings z'ekifo ky'essimu.", "Twala ku GPS panel.",
            ],
            [
                "Open location settings.", "Ggulawo GPS settings.", "Open settings za location.",
                "Go to location panel.", "Check location settings zange.", "Ggulawo awali location.",
                "Open location please.", "Launch location settings.", "Nnyamba open location panel.",
                "Show GPS settings.", "Take me to location settings.", "Ggulawo GPS for SafeBoda.",
                "Open location menu.", "Turn on GPS, open location settings.", "Check my GPS panel.",
                "Boss, open location settings.", "Go to location settings kati.", "Open phone GPS panel.",
                "Ggulawo location settings zange.", "Open GPS settings now.", "Let me see location settings.",
                "Open location config.", "Nzigulirawo GPS panel.", "Pull up location settings.",
                "Ggulawo location for Maps.", "Check location permissions in settings.",
                "Go to GPS panel please.", "Open location quickly.", "Ggulawo settings za location kati.",
                "Open GPS settings for Uber.",
            ],
        ),
    }
    for panel, (l_list, e_list) in panel_variants.items():
        for lp in l_list:
            add_single(rows, register="luganda", tool="open_settings", user_text=lp, args={"panel": panel}, rng=rng)
        for ep in e_list:
            add_single(rows, register="luglish", tool="open_settings", user_text=ep, args={"panel": panel}, rng=rng)

    # ==================================================================
    # 17. call_contact (~280)
    # ==================================================================
    lug_call_fmts = [
        "Kuba {c} essimu.", "Nkubira {c} ku ssimu.", "Yogera ne {c} ku ssimu kati.",
        "Nnyamba onkubire {c} essimu.", "Kuba ku ssimu ya {c} mangu.",
    ]
    luglish_call_fmts = [
        "Call {c}.", "Nkubira {c} please.", "Dial {c} kati.",
        "Make a call eri {c}.", "Boss, call {c}.",
    ]
    for i in range(128):
        c = CONTACTS[i % len(CONTACTS)]
        tmpl_idx = i // len(CONTACTS)
        add_single(rows, register="luganda", tool="call_contact", user_text=lug_call_fmts[tmpl_idx % len(lug_call_fmts)].format(c=c), args={"name": c}, rng=rng)
        add_single(rows, register="luglish", tool="call_contact", user_text=luglish_call_fmts[tmpl_idx % len(luglish_call_fmts)].format(c=c), args={"name": c}, rng=rng)
    for i, num in enumerate(UG_NUMBERS):
        add_single(rows, register="luganda", tool="call_contact", user_text=f"Kuba ennamba eno essimu: {num}.", args={"number": num}, rng=rng)
        add_single(rows, register="luglish", tool="call_contact", user_text=f"Dial number eno {num}.", args={"number": num}, rng=rng)

    # ==================================================================
    # 18. send_sms (~260)
    # ==================================================================
    lug_sms_fmts = [
        "Sindikira {c} SMS ng'egamba: '{m}'.",
        "Wandiikira {c} obubaka bwa SMS nti '{m}'.",
        "Nnyamba osindikire {c} SMS: '{m}'.",
    ]
    luglish_sms_fmts = [
        "Send SMS eri {c} egamba nti '{m}'.",
        "Text {c} via SMS: '{m}'.",
        "SMS {c} ogambe nti '{m}'.",
    ]
    for i in range(100):
        c = CONTACTS[i % len(CONTACTS)]
        lm, em = MSG_BODIES[i % len(MSG_BODIES)]
        add_single(rows, register="luganda", tool="send_sms", user_text=lug_sms_fmts[i % len(lug_sms_fmts)].format(c=c, m=lm), args={"name": c, "text": lm}, rng=rng)
        chosen = em if i % 2 == 0 else lm
        add_single(rows, register="luglish", tool="send_sms", user_text=luglish_sms_fmts[i % len(luglish_sms_fmts)].format(c=c, m=chosen), args={"name": c, "text": chosen}, rng=rng)
    for i, num in enumerate(UG_NUMBERS):
        lm, em = MSG_BODIES[i % len(MSG_BODIES)]
        add_single(rows, register="luganda", tool="send_sms", user_text=f"Sindikira ennamba {num} SMS nti '{lm}'.", args={"number": num, "text": lm}, rng=rng)
        add_single(rows, register="luglish", tool="send_sms", user_text=f"Send SMS to {num}: '{em}'.", args={"number": num, "text": em}, rng=rng)

    # ==================================================================
    # 19. whatsapp_send (~280)
    # ==================================================================
    lug_wa_fmts = [
        "Sindikira {c} obubaka ku WhatsApp nti '{m}'.",
        "Wandiikira {c} ku WhatsApp ogambe: '{m}'.",
        "Nnyamba osindikire {c} obubaka bwa WhatsApp: '{m}'.",
        "Tegeeza {c} ku WhatsApp nti '{m}'.",
    ]
    luglish_wa_fmts = [
        "WhatsApp {c} ogambe nti '{m}'.",
        "Send WhatsApp message eri {c}: '{m}'.",
        "Sendira {c} WhatsApp msg nti '{m}'.",
        "Boss, WhatsApp {c}: '{m}'.",
    ]
    for i in range(110):
        c = CONTACTS[(i + 5) % len(CONTACTS)]
        lm, em = MSG_BODIES[i % len(MSG_BODIES)]
        add_single(rows, register="luganda", tool="whatsapp_send", user_text=lug_wa_fmts[i % len(lug_wa_fmts)].format(c=c, m=lm), args={"name": c, "text": lm}, rng=rng)
        chosen = em if i % 2 == 0 else lm
        add_single(rows, register="luglish", tool="whatsapp_send", user_text=luglish_wa_fmts[i % len(luglish_wa_fmts)].format(c=c, m=chosen), args={"name": c, "text": chosen}, rng=rng)
    for i, num in enumerate(UG_NUMBERS):
        lm, em = MSG_BODIES[(i + 7) % len(MSG_BODIES)]
        add_single(rows, register="luganda", tool="whatsapp_send", user_text=f"Sindika obubaka ku WhatsApp eri {num}: '{lm}'.", args={"number": num, "text": lm}, rng=rng)
        add_single(rows, register="luglish", tool="whatsapp_send", user_text=f"WhatsApp {num} ogambe nti '{em}'.", args={"number": num, "text": em}, rng=rng)

    # ==================================================================
    # 20. whatsapp_share (~200)
    # ==================================================================
    lug_sh_fmts = [
        "Gabana kino ku WhatsApp: '{t}'",
        "Sindika kino ku WhatsApp nnonde ow'okukiwa: '{t}'",
        "Nnyamba ogabane bubaka buno ku WhatsApp: '{t}'",
    ]
    luglish_sh_fmts = [
        "Share kino ku WhatsApp: '{t}'",
        "Share this text on WhatsApp: '{t}'",
        "Forward kino ku WhatsApp: '{t}'",
    ]
    for i in range(100):
        p = PLACES[i % len(PLACES)]
        c = CONTACTS[i % len(CONTACTS)]
        lm, em = MSG_BODIES[i % len(MSG_BODIES)]
        if i >= len(MSG_BODIES):
            lm = f"{lm} ({p})"
            em = f"{em} ({p}, {c})"
        add_single(rows, register="luganda", tool="whatsapp_share", user_text=lug_sh_fmts[i % len(lug_sh_fmts)].format(t=lm), args={"text": lm}, rng=rng)
        add_single(rows, register="luglish", tool="whatsapp_share", user_text=luglish_sh_fmts[i % len(luglish_sh_fmts)].format(t=em), args={"text": em}, rng=rng)

    # ==================================================================
    # 21. whatsapp_read (~240)
    # ==================================================================
    wa_gen_l = [
        "Nnina obubaka obupya ku WhatsApp?", "Nsomera obubaka bwange obwa WhatsApp.",
        "Kebera WhatsApp yange oba waliwo eyampandiikidde.", "Mpummuliza mu bufunze obubaka bwange bwa WhatsApp.",
        "Ani yansindikidde obubaka ku WhatsApp leero?", "Laba obubaka obwakajja ku WhatsApp.",
        "Mbuulira ebiri ku WhatsApp yange.", "Waliwo obubaka bwonna ku WhatsApp?",
        "Nnyamba osome obubaka bwange obwa WhatsApp.", "Kebera notifications zange za WhatsApp.",
        "Obubaka ki obwakajja ku WhatsApp kati?", "Soma obubaka obutannasomwa ku WhatsApp.",
        "Waliwo eyangambye ekintu ku WhatsApp?", "Ndaga obubaka obwa WhatsApp obw'olwaleero.",
        "Nnyamba nkebera WhatsApp yange.", "Obubaka bwa WhatsApp bulimu ki?",
        "Mbuulira ani ampandiikidde ku WhatsApp.", "Soma byonna ebiri ku WhatsApp inbox yange.",
        "Laba oba waliwo obubaka ku WhatsApp.", "Nsomera obubaka bwonna obwakatuuka ku WhatsApp.",
    ]
    wa_gen_e = [
        "Nina new messages ku WhatsApp?", "Read my WhatsApp messages please.",
        "Check WhatsApp yange oba waliwo message empya.", "Summarize unread WhatsApp messages zange.",
        "Ani ampandiikidde ku WhatsApp?", "Show recent WhatsApp notifications zange.",
        "Check my WhatsApp inbox.", "Waliwo messages ki ku WhatsApp leero?",
        "Any new WhatsApp messages?", "Boss, check my WhatsApp.",
        "Read recent WhatsApp chats.", "Who texted me on WhatsApp?",
        "Summarize what came in on WhatsApp.", "Nnyamba check WhatsApp notifications.",
        "What's new on my WhatsApp?", "Show unread WhatsApp messages.",
        "Check oba waliwo message ku WhatsApp.", "Read my latest WhatsApp alerts.",
        "Any messages on WhatsApp today?", "Give me a summary of my WhatsApp messages.",
    ]
    for lp in wa_gen_l:
        add_single(rows, register="luganda", tool="whatsapp_read", user_text=lp, args={}, rng=rng,
                   tool_result_text="Tool whatsapp_read: Sarah: Oli wa? Tukulinda.",
                   final_assistant_text="Sarah yakuwandiikidde ku WhatsApp ng'abuuza gy'oli nti bakulinda.")
    for ep in wa_gen_e:
        add_single(rows, register="luglish", tool="whatsapp_read", user_text=ep, args={}, rng=rng,
                   tool_result_text="Tool whatsapp_read: Sarah: Where are you? We are waiting.",
                   final_assistant_text="Sarah yakuwandiikidde ku WhatsApp ng'abuuza where you are, bakulinda.")

    wa_chat_l_fmts = [
        "{c} yagambye ki ku WhatsApp?",
        "Nsomera obubaka bwa {c} ku WhatsApp.",
        "Kebera oba {c} yampandiikidde ku WhatsApp.",
    ]
    wa_chat_e_fmts = [
        "Check messages za {c} ku WhatsApp.",
        "What did {c} say on WhatsApp?",
        "Read WhatsApp chat ya {c}.",
    ]
    for i in range(100):
        c = CONTACTS[i % len(CONTACTS)]
        add_single(
            rows, register="luganda", tool="whatsapp_read",
            user_text=wa_chat_l_fmts[(i // len(CONTACTS) + i) % len(wa_chat_l_fmts)].format(c=c),
            args={"chat": c}, rng=rng,
            tool_result_text=f"Tool whatsapp_read: {c}: Ntuuse ku office.",
            final_assistant_text=f"{c} yagambye nti atuuse ku ofiisi.",
        )
        add_single(
            rows, register="luglish", tool="whatsapp_read",
            user_text=wa_chat_e_fmts[(i // len(CONTACTS) + i) % len(wa_chat_e_fmts)].format(c=c),
            args={"chat": c}, rng=rng,
            tool_result_text=f"Tool whatsapp_read: {c}: Arrived at the office.",
            final_assistant_text=f"{c} yagambye nti arrived at the office.",
        )

    # ==================================================================
    # 22. whatsapp_reply (~220)
    # ==================================================================
    wa_rep_l_fmts = [
        "Ddamu {c} ku WhatsApp ogambe nti '{m}'.",
        "Muddizeemu {c} ku WhatsApp: '{m}'.",
        "Nnyamba oddemu obubaka bwa {c} ku WhatsApp nti '{m}'.",
    ]
    wa_rep_e_fmts = [
        "Reply {c} ku WhatsApp nti '{m}'.",
        "Reply to {c}'s WhatsApp message: '{m}'.",
        "Ddamu {c} on WhatsApp ogambe '{m}'.",
    ]
    for i in range(110):
        c = CONTACTS[i % len(CONTACTS)]
        lm, em = MSG_BODIES[i % len(MSG_BODIES)]
        add_single(rows, register="luganda", tool="whatsapp_reply", user_text=wa_rep_l_fmts[i % len(wa_rep_l_fmts)].format(c=c, m=lm), args={"chat": c, "text": lm}, rng=rng)
        chosen = em if i % 2 == 0 else lm
        add_single(rows, register="luglish", tool="whatsapp_reply", user_text=wa_rep_e_fmts[i % len(wa_rep_e_fmts)].format(c=c, m=chosen), args={"chat": c, "text": chosen}, rng=rng)

    # ==================================================================
    # 23. multi_tool chains (~320 — 2 tools in one turn!)
    # ==================================================================
    for i in range(80):
        g1, eg1 = GROCERIES_LUG[i % len(GROCERIES_LUG)]
        g2, eg2 = GROCERIES_LUG[(i + 9) % len(GROCERIES_LUG)]
        rows.append(build_example(
            register="luganda",
            expected_tool="multi_tool",
            user_text=f"Gatta 'Gula {g1}' ne 'Gula {g2}' ku lukalala lwange lw'ebintu by'okukola.",
            tool_calls=[
                {"name": "add_todo", "arguments": {"text": f"Gula {g1}"}},
                {"name": "add_todo", "arguments": {"text": f"Gula {g2}"}},
            ],
            rng=rng,
            category="multi_tool",
            tool_result_text="Tool add_todo: To-do added.\nTool add_todo: To-do added.",
            final_assistant_text=f"Ngasse 'Gula {g1}' ne 'Gula {g2}' ku lukalala lwo.",
            turn_type="multi_tool",
        ))
        rows.append(build_example(
            register="luglish",
            expected_tool="multi_tool",
            user_text=f"Add 'Buy {eg1}' and 'Buy {eg2}' ku to-do list yange.",
            tool_calls=[
                {"name": "add_todo", "arguments": {"text": f"Buy {eg1}"}},
                {"name": "add_todo", "arguments": {"text": f"Buy {eg2}"}},
            ],
            rng=rng,
            category="multi_tool",
            tool_result_text="Tool add_todo: To-do added.\nTool add_todo: To-do added.",
            final_assistant_text=f"Ngasse 'Buy {eg1}' ne 'Buy {eg2}' ku to-do list yo.",
            turn_type="multi_tool",
        ))
    for i in range(80):
        c = CONTACTS[i % len(CONTACTS)]
        p = PLACES[i % len(PLACES)]
        lf = f"{c} abeera e {p}"
        ef = f"{c} lives in {p}"
        lt = f"Kubira {c} essimu"
        et = f"Call {c}"
        rows.append(build_example(
            register="luganda",
            expected_tool="multi_tool",
            user_text=f"Jjukira nti {lf} era ogatte '{lt}' ku lukalala lwange.",
            tool_calls=[
                {"name": "remember_fact", "arguments": {"text": lf}},
                {"name": "add_todo", "arguments": {"text": lt}},
            ],
            rng=rng,
            category="multi_tool",
            tool_result_text="Tool remember_fact: Remembered.\nTool add_todo: To-do added.",
            final_assistant_text=f"Nnaajjukira nti {lf} era ngasse '{lt}' ku lukalala lwo.",
            turn_type="multi_tool",
        ))
        rows.append(build_example(
            register="luglish",
            expected_tool="multi_tool",
            user_text=f"Remember nti {ef} and add '{et}' ku to-do list yange.",
            tool_calls=[
                {"name": "remember_fact", "arguments": {"text": ef}},
                {"name": "add_todo", "arguments": {"text": et}},
            ],
            rng=rng,
            category="multi_tool",
            tool_result_text="Tool remember_fact: Remembered.\nTool add_todo: To-do added.",
            final_assistant_text=f"Kiterese mu memory nti {ef} era ngasse '{et}' ku to-do list yo.",
            turn_type="multi_tool",
        ))

    # Additional multi_tool: create_note + add_todo (~180)
    for i in range(90):
        p = PLACES[i % len(PLACES)]
        c = CONTACTS[(i + 10) % len(CONTACTS)]
        amt = amounts[i % len(amounts)]
        lt_title = f"Olugendo {p}"
        lt_body = f"Sisinkana {c} e {p}, bajeti {amt} UGX"
        lt_todo = f"Kubira {c} essimu nga tonnasimbula"
        et_title = f"{p} trip"
        et_body = f"Meet {c} in {p}, budget {amt} UGX"
        et_todo = f"Call {c} before leaving"
        rows.append(build_example(
            register="luganda",
            expected_tool="multi_tool",
            user_text=f"Kola note ya '{lt_title}': {lt_body}, era ogatte '{lt_todo}' ku lukalala lwange.",
            tool_calls=[
                {"name": "create_note", "arguments": {"title": lt_title, "body": lt_body}},
                {"name": "add_todo", "arguments": {"text": lt_todo}},
            ],
            rng=rng,
            category="multi_tool",
            tool_result_text="Tool create_note: Note saved.\nTool add_todo: To-do added.",
            final_assistant_text=f"Nterese note ya '{lt_title}' era ngasse '{lt_todo}' ku lukalala lwo.",
            turn_type="multi_tool",
        ))
        rows.append(build_example(
            register="luglish",
            expected_tool="multi_tool",
            user_text=f"Save note '{et_title}': {et_body}, and add '{et_todo}' ku to-do list yange.",
            tool_calls=[
                {"name": "create_note", "arguments": {"title": et_title, "body": et_body}},
                {"name": "add_todo", "arguments": {"text": et_todo}},
            ],
            rng=rng,
            category="multi_tool",
            tool_result_text="Tool create_note: Note saved.\nTool add_todo: To-do added.",
            final_assistant_text=f"Note ya '{et_title}' nterese era ngasse '{et_todo}' ku to-do list yo.",
            turn_type="multi_tool",
        ))

    # ==================================================================
    # 24. Clarification turns (~200 — missing required args -> ask, NO tool!)
    # ==================================================================
    clarify_cases = [
        # (category, register, prompt, reply)
        ("alarms_timers", "luganda", "Nteerawo alarm.", "Alarm ngiteeke ku ssaawa mmeka?"),
        ("alarms_timers", "luganda", "Njagala okuteekawo alarm enkya.", "Alarm y'enkya ngiteeke ku ssaawa mmeka?"),
        ("alarms_timers", "luganda", "Tandika timer.", "Timer egende okumala eddakiika mmeka?"),
        ("alarms_timers", "luganda", "Nteerawo timer y'okufumba.", "Timer y'okufumba emale eddakiika mmeka?"),
        ("alarms_timers", "luglish", "Set an alarm please.", "Alarm ngiteeke ku ssaawa mmeka?"),
        ("alarms_timers", "luglish", "Nteerawo alarm tomorrow.", "What time enkya gy'oyagala nteekewo alarm?"),
        ("alarms_timers", "luglish", "Start a timer.", "Timer emale minutes mmeka?"),
        ("alarms_timers", "luglish", "Set timer ya tea.", "Timer ya caayi emale eddakiika mmeka?"),
        ("reminders_calendar", "luganda", "Nteerawo ekijjukizo.", "Nkujjukize ki era ku ssaawa mmeka?"),
        ("reminders_calendar", "luganda", "Nzijukiza okugenda ku ddwaliro.", "Nkujjukize lunaku ki era ku ssaawa mmeka?"),
        ("reminders_calendar", "luganda", "Gatta ensisinkano ku kalenda.", "Ensisinkano eyo eri lunaku ki era ku ssaawa mmeka?"),
        ("reminders_calendar", "luglish", "Create a reminder.", "Nkujjukize ki era ku ssaawa mmeka?"),
        ("reminders_calendar", "luglish", "Remind me okusaba passport.", "When should I remind you — lunaku ki era ku ssaawa mmeka?"),
        ("reminders_calendar", "luglish", "Add event ku calendar.", "Event eyitibwa etya era eri ku lunaku ki ne ssaawa mmeka?"),
        ("calls_sms", "luganda", "Kuba essimu.", "Ani gw'oyagala nkube essimu?"),
        ("calls_sms", "luganda", "Sindika SMS.", "Ani gw'oyagala nsindikire SMS era obubaka ki?"),
        ("calls_sms", "luglish", "Make a phone call.", "Ani gw'oyagala nkubire?"),
        ("calls_sms", "luglish", "Send an SMS please.", "SMS ngisindikire ani era message ki?"),
        ("whatsapp", "luganda", "Sindika obubaka ku WhatsApp.", "Ani gw'oyagala nsindikire obubaka ku WhatsApp era obubaka ki?"),
        ("whatsapp", "luglish", "Send a WhatsApp message.", "Ani gw'oyagala nsendire WhatsApp era ogambe ki?"),
    ]
    for cat, reg, up, ap in clarify_cases:
        rows.append(build_example(
            register=reg, expected_tool="none", user_text=up, tool_calls=[], rng=rng,
            category="clarification", tool_subset_override=CATEGORY_TOOL_SUBSETS[cat],
            plain_assistant_text=ap,
        ))
    # Contact-specific missing-message clarifications
    for i in range(45):
        c = CONTACTS[i % len(CONTACTS)]
        rows.append(build_example(
            register="luganda", expected_tool="none",
            user_text=f"Sindikira {c} obubaka ku WhatsApp.",
            tool_calls=[], rng=rng, category="clarification",
            tool_subset_override=CATEGORY_TOOL_SUBSETS["whatsapp"],
            plain_assistant_text=f"Obubaka ki bw'oyagala nsindikire {c} ku WhatsApp?",
        ))
        rows.append(build_example(
            register="luglish", expected_tool="none",
            user_text=f"Send WhatsApp message eri {c}.",
            tool_calls=[], rng=rng, category="clarification",
            tool_subset_override=CATEGORY_TOOL_SUBSETS["whatsapp"],
            plain_assistant_text=f"Message ki gy'oyagala nsindikire {c} ku WhatsApp?",
        ))
        rows.append(build_example(
            register="luganda", expected_tool="none",
            user_text=f"Sindikira {c} SMS.",
            tool_calls=[], rng=rng, category="clarification",
            tool_subset_override=CATEGORY_TOOL_SUBSETS["calls_sms"],
            plain_assistant_text=f"Obubaka ki bwa SMS bw'oyagala nsindikire {c}?",
        ))
        rows.append(build_example(
            register="luglish", expected_tool="none",
            user_text=f"Text {c} via SMS.",
            tool_calls=[], rng=rng, category="clarification",
            tool_subset_override=CATEGORY_TOOL_SUBSETS["calls_sms"],
            plain_assistant_text=f"What message should I draft for {c}?",
        ))

    # ==================================================================
    # 25. no_tool: Hard negatives + General Luganda/Luglish Q&A (~620)
    # ==================================================================
    # A) Hard negatives: mention tool keywords WITHOUT asking for an action!
    hard_negatives = [
        ("alarms_timers", "luganda", "Alarm yange tezuukusizza leero ku makya, kiki ekyinza okuba nga kyagituuseeko?", "Kebera oba volume ya alarm yali waggulu, oba Do Not Disturb teyagiziyiza, oba essimu teyazikira mu kiro."),
        ("alarms_timers", "luglish", "Why did my alarm not ring today?", "Kebera alarm volume, battery saver settings, oba oba alarm yali ku off."),
        ("whatsapp", "luganda", "WhatsApp ekozesa data mmeka okukuba essimu y'eddoboozi?", "Essimu y'eddoboozi ku WhatsApp ekozesa nga 0.5 MB okutuuka ku 1 MB buli ddakiika."),
        ("whatsapp", "luglish", "How does WhatsApp end-to-end encryption work?", "Obubaka bukwekebwa ku ssimu y'asindika era ne buzigulwa ku ssimu y'afuna yokka — ne WhatsApp tesobola kubusoma."),
        ("device", "luganda", "Lwaaki ttooci y'essimu emalawo mangu battery?", "LED y'ettaala ekozesa amasannyalaze mangi bw'esigala ng'eyaka okumala ebbanga eddene."),
        ("device", "luglish", "Does keeping Bluetooth on drain battery fast?", "Bluetooth Low Energy ekozesa battery ntono nnyo ng'etayungiddwa ku kintu, naye okugiggyako kiyamba katono."),
        ("device", "luganda", "Enjawulo wakati wa Wi-Fi ne Mobile Data ye ki?", "Wi-Fi ekuyunga mu router eri okumpi, ate Mobile Data ekozesa omukutu gw'essimu nga MTN oba Airtel."),
        ("device", "luglish", "Why is my Wi-Fi slow ku ssimu?", "Kiyinza okuva ku router okuba ewala, abantu abangi ku network emu, oba ISP speed okuba wansi."),
        ("notes_todos", "luganda", "Notes zange zonna zisigala ku ssimu yange oba zigenda ku yintaneeti?", "Notes zo zonna zisigala ku ssimu yo yokka mu database ya Ramesses; tezigenda ku yintaneeti."),
        ("notes_todos", "luglish", "Where are my to-dos stored in Ramesses?", "To-dos zo zonna ziterekebwa locally mu SQLite database ku ssimu yo."),
        ("memory", "luganda", "Kiki ekibaawo bwe nsangula ekintu mu Memory?", "Kiggyibwamu ddala mu database ya ssimu yo era siddamu kukikozesa."),
        ("memory", "luglish", "How does Ramesses memory work?", "Bw'ongamba okujjukira ekintu, nkitereka ku ssimu yo mu Room database okukikozesa mu mboozi eziddako."),
        ("reminders_calendar", "luganda", "Ekijjukizo kyange kinajja ne bwe mba sirina yintaneeti?", "Yee, ebijjukizo bya Ramesses bikolera ku ssimu yo awatali yintaneeti."),
        ("reminders_calendar", "luglish", "Do calendar events sync offline?", "Calendar app ku ssimu etereka events locally era n'ezikola sync lw'ofuna yintaneeti."),
        ("calls_sms", "luganda", "SMS emu egendamu ennukuta mmeka?", "SMS emu eya bulijjo egendamu ennukuta 160 (oba 70 singa mulimu emoji oba ennukuta ez'enjawulo)."),
        ("calls_sms", "luglish", "What is Uganda's international dialing code?", "Uganda's country dialing code is +256."),
    ]
    for cat, reg, up, ap in hard_negatives:
        rows.append(build_example(
            register=reg, expected_tool="none", user_text=up, tool_calls=[], rng=rng,
            category="no_tool", tool_subset_override=CATEGORY_TOOL_SUBSETS[cat],
            plain_assistant_text=ap,
        ))

    # B) East African Luganda clock conversion Q&A (38 * 2 = 76 examples!)
    for ltm, h, m in LUGANDA_TIMES:
        ampm = "AM" if h < 12 else "PM"
        h12 = 12 if (h % 12 == 0) else (h % 12)
        eng_t = f"{h12}:{m:02d} {ampm}"
        rows.append(build_example(
            register="luganda", expected_tool="none",
            user_text=f"{ltm.capitalize()} zibeera ssaawa mmeka ku ssaawa y'Abazungu?",
            tool_calls=[], rng=rng, plain_assistant_text=f"{ltm.capitalize()} ye {eng_t} ({h:02d}:{m:02d}).",
        ))
        rows.append(build_example(
            register="luglish", expected_tool="none",
            user_text=f"What time is '{ltm}' in English?",
            tool_calls=[], rng=rng, plain_assistant_text=f"'{ltm}' is {eng_t} ({h:02d}:{m:02d}).",
        ))

    # C) Arithmetic & UGX everyday math (~120 examples!)
    for i in range(60):
        a = 12 + (i * 7) % 85
        b = 3 + (i * 5) % 25
        if i % 3 == 0:
            ans = a * b
            rows.append(build_example(register="luganda", expected_tool="none", user_text=f"Omuwendo gwa {a} kubisaamu {b} gwe guwa?", tool_calls=[], rng=rng, plain_assistant_text=f"{a} × {b} = {ans}."))
            rows.append(build_example(register="luglish", expected_tool="none", user_text=f"What is {a} times {b}?", tool_calls=[], rng=rng, plain_assistant_text=f"{a} × {b} = {ans}."))
        elif i % 3 == 1:
            unit = [2500, 3000, 4500, 5000, 7500, 10000, 15000, 20000][i % 8]
            qty = 2 + (i % 9)
            tot = unit * qty
            g, eg = GROCERIES_LUG[i % len(GROCERIES_LUG)]
            rows.append(build_example(register="luganda", expected_tool="none", user_text=f"Singa {g} agula {unit:,} UGX, {qty} zigula mmeka?", tool_calls=[], rng=rng, plain_assistant_text=f"{unit:,} × {qty} = {tot:,} UGX."))
            rows.append(build_example(register="luglish", expected_tool="none", user_text=f"If 1 {eg} costs {unit:,} UGX, how much are {qty}?", tool_calls=[], rng=rng, plain_assistant_text=f"{unit:,} × {qty} = {tot:,} UGX."))
        else:
            people = 2 + (i % 6)
            bill = people * ([15000, 20000, 25000, 30000, 40000, 50000][i % 6])
            each = bill // people
            rows.append(build_example(register="luganda", expected_tool="none", user_text=f"Singa abantu {people} bagabana ssente {bill:,} UGX, buli omu afuna mmeka?", tool_calls=[], rng=rng, plain_assistant_text=f"{bill:,} ÷ {people} = {each:,} UGX buli omu."))
            rows.append(build_example(register="luglish", expected_tool="none", user_text=f"Split a bill of {bill:,} UGX among {people} people.", tool_calls=[], rng=rng, plain_assistant_text=f"{bill:,} ÷ {people} = {each:,} UGX per person."))

    # D) Luganda <-> English vocabulary & phrase translation (~140 examples!)
    vocab_pairs = [
        ("Wasuze otya?", "Good morning (how did you sleep?)"),
        ("Osiibye otya?", "How has your day been?"),
        ("Sula bulungi", "Good night (sleep well)"),
        ("Webale nnyo", "Thank you very much"),
        ("Tewali mutawaana", "No problem / You're welcome"),
        ("Ndi mu kkubo", "I am on my way"),
        ("Kino kigula mmeka?", "How much does this cost?"),
        ("Oli wa?", "Where are you?"),
        ("Tunaalabagana enkya", "We will see each other tomorrow"),
        ("Nkwagala", "I love you"),
        ("Nsonyiwa", "I am sorry / Forgive me"),
        ("Nnyamba", "Please help me"),
        ("Guma", "Be strong / Take heart"),
        ("Mpola mpola", "Slowly / Step by step"),
        ("Kola bulungi", "Well done / Good job"),
        ("Enkuba etonnya", "It is raining"),
        ("Omusana gwaka", "The sun is shining"),
        ("Nnyonta ennuma", "I am thirsty"),
        ("Enjala ennuma", "I am hungry"),
        ("Emmere ewooma", "The food is delicious"),
        ("Njagala amazzi", "I want water"),
        ("Genda bulungi", "Go well / Safe journey"),
        ("Tukusanyukidde", "Welcome"),
        ("Linnya lyo gwe ani?", "What is your name?"),
        ("Nva mu Uganda", "I come from Uganda"),
        ("Mbeera mu Kampala", "I live in Kampala"),
        ("Njogera Luganda katono", "I speak a little Luganda"),
        ("Ssitegedde", "I did not understand"),
        ("Ddamu mpola", "Please repeat slowly"),
        ("Ssaawa ziri mmeka?", "What time is it?"),
        ("Leero lunaku ki?", "What day is today?"),
        ("Enkya", "Tomorrow"),
        ("Eggulo", "Yesterday"),
        ("Leero", "Today"),
        ("Kati", "Now"),
        ("Oluvannyuma", "Later"),
        ("Wano", "Here"),
        ("Wali", "There"),
        ("Ewaka", "At home"),
        ("Ku mulimu", "At work"),
        ("Ku ssomero", "At school"),
        ("Ku katale", "At the market"),
        ("Ku ddwaliro", "At the hospital / clinic"),
        ("Mukwano gwange", "My friend"),
        ("Abaana bange", "My children"),
        ("Obulamu bulungi", "Life is good"),
        ("Mirembe", "Peace"),
        ("Katonda akukuume", "May God protect you"),
        ("Agali awamu ge galuma ennyama", "Unity is strength"),
        ("Omwana atagenda asibira nnyina", "A child who never travels thinks only their mother cooks well"),
        ("Akutwala ekiro omusiima bukedde", "You appreciate a helper in the dark once morning comes"),
        ("Ky'otonalya tokyesunga", "Do not count on what you have not yet eaten"),
        ("Obugagga bukulemberwa kufuba", "Wealth comes from hard work"),
        ("Ekitabo", "Book"),
        ("Essimu", "Phone"),
        ("Emmotoka", "Car"),
        ("Ennyumba", "House"),
        ("Omugga", "River"),
        ("Ennyanja", "Lake"),
        ("Olusozi", "Hill / Mountain"),
        ("Ekkubo", "Road / Path"),
        ("Omuti", "Tree"),
        ("Ekibuga", "City / Town"),
        ("Ekyalo", "Village"),
        ("Omusomesa", "Teacher"),
        ("Omuyizi", "Student"),
        ("Omusawo", "Doctor / Nurse"),
        ("Omulimi", "Farmer"),
        ("Omusuubuzi", "Trader / Businessperson"),
        ("Essanyu", "Joy / Happiness"),
    ]
    for lg, en in vocab_pairs:
        rows.append(build_example(
            register="luganda", expected_tool="none",
            user_text=f"Ekigambo '{lg}' kitegeeza ki mu Lungereza?",
            tool_calls=[], rng=rng,
            plain_assistant_text=f"'{lg}' mu Lungereza kitegeeza: '{en}'.",
        ))
        rows.append(build_example(
            register="luglish", expected_tool="none",
            user_text=f"How do you say '{en}' in Luganda?",
            tool_calls=[], rng=rng,
            plain_assistant_text=f"In Luganda, '{en}' is '{lg}'.",
        ))

    # E) General Q&A, greetings, identity, tech, coding (~100 examples!)
    general_qa = [
        ("luganda", "Oli otya?", "Gyendi bulungi, webale kubuuza! Nkuyambe ntya leero?"),
        ("luganda", "Wasuze otya?", "Nsuze bulungi nnyo, webale! Ggwe wasuze otya?"),
        ("luganda", "Osiibye otya?", "Nsiibye bulungi, webale! Nkuyambe ki kati?"),
        ("luganda", "Ggwe ani?", "Nze Ramesses, omuyambi wa AI ow'oku ssimu okuva mu Carthigan akolera wansi awatali yintaneeti."),
        ("luganda", "Carthigan kye ki?", "Carthigan (carthigan.com) kitongole kya tekinologiya n'okunoonyereza ekikola software etaliiko bwa kkampuni nnene, edge AI ekolera ku ssimu awatali yintaneeti, ebikozesebwa mu myuziki, n'ebyenjigiriza bya tekinologiya."),
        ("luganda", "Okola awatali yintaneeti?", "Yee, nkola ku ssimu yo butereevu awatali yintaneeti. Ebintu byo byonna bisigala ku ssimu yo."),
        ("luganda", "Webale nnyo!", "Tewali mutawaana! Bw'oba olina ekirala, mbuulira."),
        ("luganda", "Kampala ye kibuga ekikulu ekya Uganda?", "Yee, Kampala kye kibuga ekikulu ekya Uganda, era kiri ku nnyanja Nalubaale."),
        ("luganda", "Ennyanja Nalubaale eyitibwa etya mu Lungereza?", "Ennyanja Nalubaale mu Lungereza eyitibwa Lake Victoria."),
        ("luganda", "Omugga Kiyira guyitibwa gutya mu Lungereza?", "Omugga Kiyira mu Lungereza guyitibwa River Nile, era guva mu nnyanja Nalubaale e Jinja."),
        ("luganda", "Mpa amagezi g'okutereka ssente buli mwezi.", "1) Teekawo bajeti y'ebintu ebikulu.\n2) Tereka ekitundu ku musaala gwo nga tonnagula birala.\n3) Wandiika byonna by'osaasaanya."),
        ("luganda", "Nnyonyola enjawulo wakati wa HTTP ne HTTPS.", "HTTP esindika data nga teriiko kakuuma, ate HTTPS ekozesa TLS okukweka amawulire ku kkubo."),
        ("luganda", "Nnyonyola mu bufunze kye bayita RAM ku kompyuta.", "RAM kye kifo eky'amangu kompyuta oba essimu mw'etereka pulogulaamu z'ekolako kati."),
        ("luganda", "Kiki ekireeta enkuba?", "Amazzi agalinnya mu bbanga ng'omukka ganyogoga ne gakola ebire, oluvannyuma ne gatonnya wansi ng'enkuba."),
        ("luganda", "Lwaaki omusana gwa mugaso eri ebimera?", "Ebimera bikozesa ekitangaala ky'omusana mu photosynthesis okwekolera emmere n'okufulumya oxygen."),
        ("luganda", "Mpandiikira olukalala lw'ennaku za wiiki mu Luganda.", "Mmande, Lwakubiri, Lwakusatu, Lwakuna, Lwakutaano, Lwomukaaga, Ssande."),
        ("luganda", "Bala okuva ku emu okutuuka ku kkumi mu Luganda.", "Emu, bbiri, ssatu, nnya, ttaano, mukaaga, musanvu, munaana, mwenda, kkumi."),
        ("luganda", "Lwaaki tukozesa passwords ez'amaanyi?", "Ziziyiza ababbi b'oku yintaneeti okuyingira mu akaunti zo n'okubba amawulire oba ssente zo."),
        ("luganda", "Nnyamba onnyonyole kye bayita algorithm.", "Algorithm ye mitendera emitongole egirondoolwa okugonjoola ekizibu mu kompyuta."),
        ("luganda", "Ssente za Uganda ziyitibwa zitya?", "Ziyitibwa Ugandan Shilling (UGX)."),
        ("luganda", "Bintu ki ebyetaagisa okufumba caayi w'amata?", "Amazzi, amajaani, amata, sukaali, n'entangawuzi oba omuddo gwa caayi."),
        ("luganda", "Lwaaki omuntu alina okunywa amazzi agamala buli lunaku?", "Amazzi gayamba okutambuza omusaayi, okukuuma ebbugumu ly'omubiri, n'okumenya emmere."),
        ("luganda", "Nsaba akagambo katono ak'okuyozaayoza mukwano gwange ku mazaalibwa.", "Nkwagaliza amazaalibwa amalungi mukwano gwange! Mukama akuwe obulamu obulungi n'emikisa mingi."),
        ("luganda", "Gamba ku matooke.", "Matooke mmere nkulu mu Buganda ne Uganda yonna, efumbibwa okuva mu bitooke mu ndagala oba ne bigoyebwa."),
        ("luganda", "Okuva e Kampala okugenda e Jinja kiwanvu kyenkana wa?", "Kuli nga kiromita 80, era kitwala essaawa nga bbiri okusinziira ku kalippagano."),
        ("luglish", "Hey, oli otya?", "Gyendi bulungi! Nkuyambe ntya leero?"),
        ("luglish", "Who built you?", "Nze Ramesses, AI assistant from Carthigan (carthigan.com), running 100% offline ku ssimu yo."),
        ("luglish", "Okola offline ddala?", "Yee, nkola 100% offline ku ssimu yo — data yo teva ku device."),
        ("luglish", "Write Python code ya Hello World.", '```python\nprint("Hello, world!")\n```'),
        ("luglish", "Nnyonyola API kye ki mu bufunze.", "API ze ngeri pulogulaamu bbiri ze ziwuliziganyamu okugabana data oba emirimu."),
        ("luglish", "Solve 3x + 6 = 21.", "3x + 6 = 21 → 3x = 15 → x = 5."),
        ("luglish", "Mpa 3 tips z'okuyiga Kotlin mangu.", "1) Yiga syntax, null safety, ne data classes.\n2) Zimba small Android Compose app.\n3) Practice buli lunaku."),
        ("luglish", "Difference wakati wa git pull ne git fetch ye ki?", "`git fetch` edownloadinga changes nga tekyusizza branch yo; `git pull` ekola fetch n'emerge-inga."),
        ("luglish", "Webale nnyo bro!", "Tewali mutawaana! Let me know bw'oba oyagala ekirala."),
        ("luglish", "Explain machine learning mu Luganda.", "Machine learning ye nkola kompyuta mw'eyigira okuva ku data ennyingi okulaba patterns nga tewali agiwandiikidde buli tteeka."),
        ("luglish", "Write Kotlin function ekuba fib(n).", "```kotlin\nfun fib(n: Int): Int = if (n <= 1) n else fib(n - 1) + fib(n - 2)\n```"),
        ("luglish", "Ndi munakuwavu leero, mpa ekigambo ekizzaamu amaanyi.", "Guma mukwano — buli lunaku oluzibu luggwaawo. Twala akaseera owummuleko, ojja kuyita mu kino."),
        ("luglish", "Mpa SQL query ya okufuna users bonna okuva mu table ya users.", "```sql\nSELECT * FROM users;\n```"),
        ("luglish", "What is the square root of 169?", "√169 = 13."),
        ("luglish", "Enjawulo wakati wa SSD ne HDD ye ki?", "SSD ekozesa flash memory era ya mangu nnyo; HDD ekozesa spinning disk era esinga kuba mpola."),
        ("luglish", "What can you do for me?", "Nsobola okukuyamba ku notes, to-dos, reminders, alarms, WhatsApp, SMS, photos, PDFs, ne Q&A — byonna offline."),
        ("luglish", "Explain DNS mu line emu.", "DNS ye 'phonebook' ya yintaneeti ekyusa domain names nga carthigan.com okufuuka IP addresses."),
        ("luglish", "Why is battery draining fast ku Android?", "Screen brightness ennene, GPS/hotspot ku on, background apps ennyingi, oba poor signal."),
        ("luglish", "Write a bash command y'okukebera disk space.", "```bash\ndf -h\n```"),
        ("luglish", "Nnyonyola CPU vs GPU.", "CPU erina cores ntono ez'amaanyi ezikola emirimu egya bulijjo; GPU erina cores nkumi na nkumi ezikola parallel math."),
        ("luglish", "What is Carthigan working on?", "Carthigan (carthigan.com) ekola sovereign software, offline edge AI, audio tools, n'ebyenjigiriza bya tekinologiya."),
        ("luglish", "Mpa joke entono.", "Lwaaki programmer yayagala enzikiza? Kubanga ekitangaala kireeta bugs!"),
        ("luglish", "Thanks, bye!", "Webale nnyo, laba bulungi!"),
        ("luglish", "Write a Python function to reverse a string.", "```python\ndef reverse_text(s: str) -> str:\n    return s[::-1]\n```"),
        ("luglish", "What is JSON?", "JSON (JavaScript Object Notation) ye text format ennyangu ey'okutereka n'okusindika structured data nga key-value pairs."),
    ]
    for reg, up, ap in general_qa:
        rows.append(build_example(register=reg, expected_tool="none", user_text=up, tool_calls=[], rng=rng, plain_assistant_text=ap))

    # Additional Ugandan geography & percentage/discount no_tool Q&A (~220)
    for i, place in enumerate(PLACES):
        rows.append(build_example(
            register="luganda", expected_tool="none",
            user_text=f"{place} ekisangibwa mu Uganda?",
            tool_calls=[], rng=rng,
            plain_assistant_text=f"Yee, {place} kifo ekimanyiddwa mu Uganda.",
        ))
        rows.append(build_example(
            register="luglish", expected_tool="none",
            user_text=f"Is {place} located in Uganda?",
            tool_calls=[], rng=rng,
            plain_assistant_text=f"Yes, {place} is a well-known area/town in Uganda.",
        ))
    for i in range(60):
        base = [20000, 30000, 40000, 50000, 80000, 100000, 150000, 200000, 250000, 500000][i % 10]
        pct = [5, 10, 15, 20, 25, 30][i // 10]
        disc = base * pct // 100
        net = base - disc
        rows.append(build_example(
            register="luganda", expected_tool="none",
            user_text=f"Ebitundu {pct}% ku ssente {base:,} UGX ziba mmeka?",
            tool_calls=[], rng=rng,
            plain_assistant_text=f"{pct}% ku {base:,} UGX ziba {disc:,} UGX (singa kiba kukendeeza bbeeyi, osasula {net:,} UGX).",
        ))
        rows.append(build_example(
            register="luglish", expected_tool="none",
            user_text=f"What is {pct}% of {base:,} UGX?",
            tool_calls=[], rng=rng,
            plain_assistant_text=f"{pct}% of {base:,} UGX is {disc:,} UGX (after a {pct}% discount, the total is {net:,} UGX).",
        ))

    return rows


def validate_row(row: dict[str, Any]) -> None:
    expected = row["expected_tool"]
    calls = json.loads(row["tool_calls_json"])
    msgs = row["messages"]
    assert msgs[0]["role"] == "system"
    assert any(m["role"] == "user" for m in msgs)

    if expected == "none":
        assert calls == [], f"no_tool row had tool_calls: {calls}"
        assert "<|tool_call_start|>" not in msgs[-1]["content"]
        return

    assert len(calls) >= 1, f"Missing tool calls for {expected}"
    if expected != "multi_tool":
        assert len(calls) == 1 and calls[0]["name"] == expected

    for call in calls:
        cname = call["name"]
        assert cname in TOOL_SCHEMAS, f"Unknown tool: {cname}"
        args = call["arguments"]
        schema = TOOL_SCHEMAS[cname]["parameters"]
        props = schema.get("properties", {})
        for req in schema.get("required", []):
            assert req in args and args[req] not in (None, ""), f"Missing required {req} for {cname}: {args}"
        for k, v in args.items():
            assert k in props, f"Unknown arg {k} for {cname}"
            t = props[k]["type"]
            if t == "string":
                assert isinstance(v, str), f"{cname}.{k} must be str"
                if "enum" in props[k]:
                    assert v in props[k]["enum"], f"{cname}.{k}={v} not in {props[k]['enum']}"
            elif t == "integer":
                assert isinstance(v, int) and not isinstance(v, bool), f"{cname}.{k} must be int"
            elif t == "boolean":
                assert isinstance(v, bool), f"{cname}.{k} must be bool"
        if cname == "set_alarm" and "hour" in args:
            assert 0 <= args["hour"] <= 23 and 0 <= args["minute"] <= 59
        if cname == "set_timer":
            assert ("minutes" in args and args["minutes"] > 0) or (
                "length_seconds" in args and args["length_seconds"] > 0
            )
        if "time" in args:
            assert re.fullmatch(r"\d{2}:\d{2}", args["time"]), f"Invalid HH:MM: {args['time']}"

    expected_tag = format_tool_calls(calls)
    assert any(m["role"] == "assistant" and expected_tag in m["content"] for m in msgs), (
        f"Assistant message missing expected tool call tag: {expected_tag}"
    )


def assign_stratified_splits(rows: list[dict[str, Any]], rng: random.Random) -> dict[str, list[dict[str, Any]]]:
    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for r in rows:
        key = r["user_prompt"].strip().lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(r)

    buckets: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in deduped:
        buckets[(r["expected_tool"], r["register"])].append(r)

    splits: dict[str, list[dict[str, Any]]] = {"train": [], "validation": [], "test": []}
    for key in sorted(buckets.keys()):
        group = buckets[key]
        rng.shuffle(group)
        n = len(group)
        n_test = max(1, round(n * 0.10)) if n >= 5 else 0
        n_val = max(1, round(n * 0.10)) if n >= 5 else 0
        n_train = n - n_val - n_test
        splits["train"].extend(group[:n_train])
        splits["validation"].extend(group[n_train : n_train + n_val])
        splits["test"].extend(group[n_train + n_val :])

    counter = 1
    for split_name in ("train", "validation", "test"):
        rng.shuffle(splits[split_name])
        for row in splits[split_name]:
            row["id"] = f"nlt-{counter:05d}"
            row["split"] = split_name
            counter += 1

    train_p = {r["user_prompt"].strip().lower() for r in splits["train"]}
    val_p = {r["user_prompt"].strip().lower() for r in splits["validation"]}
    test_p = {r["user_prompt"].strip().lower() for r in splits["test"]}
    assert train_p.isdisjoint(val_p), "Leak between train and validation"
    assert train_p.isdisjoint(test_p), "Leak between train and test"
    assert val_p.isdisjoint(test_p), "Leak between validation and test"
    return splits


def write_outputs(splits: dict[str, list[dict[str, Any]]]) -> None:
    data_dir = OUT_DIR / "data"
    jsonl_dir = OUT_DIR / "jsonl"
    review_dir = OUT_DIR / "review"
    data_dir.mkdir(parents=True, exist_ok=True)
    jsonl_dir.mkdir(parents=True, exist_ok=True)
    review_dir.mkdir(parents=True, exist_ok=True)

    msg_struct = pa.struct([("role", pa.string()), ("content", pa.string())])
    arrow_schema = pa.schema([
        ("id", pa.string()),
        ("split", pa.string()),
        ("register", pa.string()),
        ("category", pa.string()),
        ("expected_tool", pa.string()),
        ("requires_confirmation", pa.bool_()),
        ("turn_type", pa.string()),
        ("user_prompt", pa.string()),
        ("tools", pa.string()),
        ("messages", pa.list_(msg_struct)),
        ("tool_calls_json", pa.string()),
        ("needs_native_review", pa.bool_()),
    ])

    for split_name, rows in splits.items():
        cols = {field.name: [r[field.name] for r in rows] for field in arrow_schema}
        table = pa.table(cols, schema=arrow_schema)
        pq.write_table(table, data_dir / f"{split_name}.parquet", compression="snappy")

        with (jsonl_dir / f"{split_name}.jsonl").open("w", encoding="utf-8", newline="\n") as f:
            for r in rows:
                ordered = {field.name: r[field.name] for field in arrow_schema}
                f.write(json.dumps(ordered, ensure_ascii=False) + "\n")

    # Export validation + test split for native-speaker QA review
    review_rows = list(splits["validation"]) + list(splits["test"])
    with (review_dir / "native_review_sheet.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "id", "split", "register", "category", "expected_tool", "user_prompt",
            "tool_calls_json", "corrected_luganda_prompt", "reviewer_notes", "approved",
        ])
        for r in review_rows:
            writer.writerow([
                r["id"], r["split"], r["register"], r["category"], r["expected_tool"],
                r["user_prompt"], r["tool_calls_json"], "", "", "",
            ])


def main() -> None:
    rng = random.Random(SEED)
    rows = generate_all(rng)
    for row in rows:
        validate_row(row)
    splits = assign_stratified_splits(rows, rng)
    write_outputs(splits)

    total = sum(len(v) for v in splits.values())
    by_tool = Counter(r["expected_tool"] for s in splits.values() for r in s)
    by_reg = Counter(r["register"] for s in splits.values() for r in s)
    by_cat = Counter(r["category"] for s in splits.values() for r in s)
    print(f"Generated and validated {total} examples:")
    for s in ("train", "validation", "test"):
        print(f"  {s:10s}: {len(splits[s])}")
    print(f"Registers: {dict(by_reg)}")
    print(f"Categories: {dict(by_cat)}")
    print(f"Tools covered: {len([k for k in by_tool if k not in ('none', 'multi_tool')])} / 22 (+ {by_tool['multi_tool']} multi_tool, {by_tool['none']} none)")
    for k, v in sorted(by_tool.items()):
        print(f"  {k:22s}: {v}")


if __name__ == "__main__":
    main()
