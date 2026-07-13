from datetime import datetime
from zoneinfo import ZoneInfo
import re

# Time zones
IST = ZoneInfo("Asia/Kolkata")
CST = ZoneInfo("America/Chicago")

# Input with comments and AM/PM
time_slots = [
    "12:30 PM – 01:00 PM IST  > Change execution",
    "01:00 PM – 01:30 PM IST  > Validation",
    "01:30 PM IST             > Go/No-Go decision",
    "01:30 PM – 02:00 PM IST   > Rollback (if needed)",
    "2:30 PM – 03:00 PM IST    > Post-rollback validation"
]

# Automatically use current IST date
reference_date = datetime.now(IST).strftime("%Y-%m-%d")

def convert_time(time_str):
    dt = datetime.strptime(
        f"{reference_date} {time_str}",
        "%Y-%m-%d %I:%M %p"
    )
    dt = dt.replace(tzinfo=IST)
    return dt.astimezone(CST)

for slot in time_slots:

    # Split timing and comment
    parts = slot.split(">")
    time_part = parts[0].strip()
    comment = parts[1].strip()

    # Handle time range
    if "–" in time_part:

        match = re.match(
            r"(\d{1,2}:\d{2}\s*[AP]M)\s*–\s*(\d{1,2}:\d{2}\s*[AP]M)\s*IST",
            time_part
        )

        start_ist = match.group(1)
        end_ist = match.group(2)

        start_cst = convert_time(start_ist)
        end_cst = convert_time(end_ist)

        result = (
            f"{start_cst.strftime('%I:%M %p')} – "
            f"{end_cst.strftime('%I:%M %p')} CST"
        )

    # Handle single time
    else:

        match = re.match(
            r"(\d{1,2}:\d{2}\s*[AP]M)\s*IST",
            time_part
        )

        single_ist = match.group(1)

        single_cst = convert_time(single_ist)

        result = f"{single_cst.strftime('%I:%M %p')} CST"

    # Final output
    print(f"{result}  > {comment}")