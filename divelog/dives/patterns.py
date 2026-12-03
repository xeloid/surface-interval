"""Regexes for the fields of a typed dive-computer printout, and the label words around them."""

import re


# "Dive No. 581" - but NOT "DC Dive no. 1", which is the dive computer's own counter.
DIVE_LABEL = re.compile(r"(?<![A-Za-z])(?<!DC )Dive\s*No[.,:]?", re.I)
# The number after the label, unless it is really the start of the date: "Dive No. 26/09/2008" means
# the dive number was unreadable and 26 is the day of the month.
DIVE_NO = re.compile(DIVE_LABEL.pattern + r"\s*[#:]?\s*(\d{1,4})\b(?!\s*/\s*\d)", re.I)
INFO = re.compile(r"Information\s+from\s+dive\s+computer", re.I)
COMPUTED = re.compile(r"Information\s+Computed", re.I)
DATE_OF_DIVE = re.compile(r"Date\s*of\s*Dive", re.I)

DATE_STRICT = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
DATE_JUNK = re.compile(r"\S*\d{1,2}/\d{4}\b\S*|\b\d{8,10}\b|\b\d{1,2}/\d{1,2}/\d{4}\b")
PHOTO_STAMP = re.compile(r"\b((?:19|20)\d{2}):(\d{2}):(\d{2})\s+\d{2}:\d{2}:\d{2}\b")
PHOTO_NAME_NO = re.compile(r"(\d{3,4})\s*\.?\s*jpe?g", re.I)

TIME_12H = r"(\d{1,2}):(\d{2})\s*([AaPp])\.?\s*[Mm]"
START_TIME = re.compile(r"Start\s*Time\s*" + TIME_12H)
END_TIME = re.compile(r"End\s*Time\s*" + TIME_12H)
DIVE_TIME = re.compile(r"Dive\s*Time\s*(\d{1,3}):(\d{2})")
MAX_DEPTH = re.compile(r"Max\s*Depth\s*(\d{1,3}(?:\.\d)?)\s*m\b", re.I)
WATER_TEMP = re.compile(r"Water\s*Temp[.,\s]*Max\s*Depth\s*(-?\d{1,2}(?:\.\d)?)\s*[°º˚o]?\s*C\b", re.I)
AIR_TEMP = re.compile(r"Air\s*Temp\.?\s*(-?\d{1,2}(?:\.\d)?)\s*[°º˚o]?\s*C\b", re.I)

# Standalone value lines, used when OCR lists all labels first and the values afterwards.
V_DEPTH = re.compile(r"(?m)^\W{0,2}(\d{1,3}\.\d)\s*m\b")
V_DIVE_TIME = re.compile(r"(?m)^\W{0,2}(\d{1,3}):(\d{2})\W*$")
V_TIME = re.compile(r"(?m)^\W{0,2}" + TIME_12H)

# Text from the printout's right-hand column that bleeds into a field's line (OCR may garble it).
RIGHT_PHRASES = ["dive manually added", "dive modified", "tissue pressures invalid", "cylinder size",
                 "working pressure", "cylinder pressure", "information computed", "average depth"]
RIGHT_COLUMN = re.compile(r"Cylinder|Working Pressure|Information Computed|Average Depth|Surface Air|"
                          r"Air Used|Standard Volume|Pressure per|\bStart \d|\bEnd \d|End of dive|Max Depth", re.I)

NOISE_LEAD = re.compile(r"^[\s\[\]|\d+\-_.:~=<>()©®£$&*‘’“”'\"]+(?=[A-Za-z])")  # depth-chart bleed-through

FIELD_LABELS = {
    "partner": r"Partner",
    "dive_master": r"Dive\s*Master",
    "boat": r"Dive\s*Boat",
    "weather": r"Weather",
    "visibility": r"Visibility",
}
KEEP_SHORT = {"ss", "mv", "hmas", "st", "mt", "pt", "pj", "pjs", "ok", "mr", "dr", "ms"}
