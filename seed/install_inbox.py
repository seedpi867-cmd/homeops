"""Drop a representative mock inbox into inputs/email_drop/.

30 emails covering all 9 categories. Re-runnable; existing files are skipped.

These represent the *kind* of mail that arrives in Sarah's life on a typical
busy week. The agent has to:
- recognise them
- extract dates from several
- detect that 3 emails refer to the same field trip (dedup)
- pull a few into draftable RSVPs / scheduling responses
- escalate the unusual bill, the medical scheduling needs, the relationship
  staleness signal, the conflict
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DROP = ROOT / "inputs" / "email_drop"
DROP.mkdir(parents=True, exist_ok=True)

NOW = datetime(2026, 5, 9, 6, 30)


def H(days_ago: float) -> datetime:
    return NOW - timedelta(days=days_ago)


def write(idx: int, sender: str, subject: str, body: str,
          received: datetime) -> Path:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "sarah.lin@example.com"
    msg["Subject"] = subject
    msg["Date"] = format_datetime(received)
    h = hashlib.sha1(f"{idx}:{subject}".encode()).hexdigest()[:10]
    msg["Message-Id"] = f"<{h}@homeops-seed>"
    msg.set_content(body)
    fname = f"{received.strftime('%Y%m%d-%H%M%S')}-{idx:02d}-{h}.eml"
    path = DROP / fname
    if not path.exists():
        path.write_bytes(bytes(msg))
    return path


EMAILS = [
    # --- school_action (5) ---
    (1, "office@oakridge-middle.edu",
     "PERMISSION SLIP — Owen — Newspaper Museum field trip Friday May 15",
     "Hello families,\n\nOwen's 7th grade class has a field trip to the "
     "Newspaper Museum on Friday May 15. Permission slips and the $12 bus "
     "fee must be returned by THIS THURSDAY May 13. The slip is attached "
     "and also available in the parent portal.\n\nThank you,\nOakridge "
     "Middle Office",
     H(0.2)),
    (2, "office@oakridge-middle.edu",
     "REMINDER: Newspaper Museum permission slip due Thursday",
     "A reminder that Owen's permission slip and $12 fee for the May 15 "
     "Newspaper Museum trip are due by Thursday May 13.\n\nOakridge "
     "Middle Office",
     H(0.05)),
    (3, "principal@oakridge-middle.edu",
     "Field Trip Friday May 15 — bus departs 8:15am",
     "A note for parents whose students are attending the May 15 trip: the "
     "bus departs Oakridge at 8:15am sharp. Please ensure students bring "
     "a sack lunch and water bottle.\n\nMs. Halverson, Principal",
     H(0.02)),
    (4, "registrar@bridgeport-elementary.edu",
     "504 Plan annual review for Maya Lin — schedule by May 30",
     "Hi Sarah,\n\nMaya's 504 plan annual review is due by the end of May. "
     "Please reply with three time windows you're available the weeks of "
     "May 25 or June 1, and we'll coordinate with Mrs. Janson and the "
     "school psychologist.\n\nThank you,\nBridgeport Elementary Registrar",
     H(1.1)),
    (5, "office@oakridge-middle.edu",
     "Spring band concert — RSVP for parent attendance May 22",
     "Owen's spring band concert is Friday May 22 at 7:00pm in the Oakridge "
     "auditorium. Please RSVP via the parent portal so we can plan seating "
     "by May 18.\n\nOakridge Middle Office",
     H(0.5)),

    # --- school_fyi (3) ---
    (6, "newsletter@oakridge-middle.edu",
     "Oakridge Middle Weekly Newsletter — Week of May 4",
     "In this week's newsletter:\n- Yearbook orders due June 1\n- Spirit "
     "week May 11-15\n- New PE schedule starts May 18\n- Library closure "
     "May 27 for inventory\n\n(Read on parent portal)",
     H(2.0)),
    (7, "newsletter@bridgeport-elementary.edu",
     "Bridgeport Elementary Newsletter",
     "Greetings families,\n\nA gentle reminder that the spring book fair "
     "runs all next week. Mrs. Lopez has shared a wonderful poem the third "
     "graders wrote — see attached.\n\nMs. Demetri, Principal",
     H(2.5)),
    (8, "communications@oakridge-middle.edu",
     "PTSO Auction — volunteer signups still open",
     "The PTSO Auction needs volunteers for setup the night of May 30 and "
     "cleanup the morning of May 31. No pressure — only sign up if it "
     "works for your family.\n\nPTSO Communications",
     H(3.1)),

    # --- sports_schedule (2) ---
    (9, "rivera@buckmanswim.example",
     "Saturday meet TIME CHANGE — now 7:00am warmups",
     "Swim families,\n\nThe district moved Saturday's meet up to a 7am "
     "warmup (was 9am). Maya needs to be at Buckman Pool at 6:50. Heats "
     "post at 7:30. Should wrap by 11.\n\nCoach Rivera",
     H(0.7)),
    (10, "daniels.soccer@example",
     "Soccer practice Tuesday MOVED to 4:00pm (was 4:30)",
     "Hi families — practice this Tuesday May 12 is now 4:00–5:30 due to "
     "field availability. Same location.\n\nCoach Daniels",
     H(0.4)),

    # --- sports_ask (2) ---
    (11, "daniels.soccer@example",
     "Need a snack volunteer for May 24 game",
     "Hi all — we still need someone to bring snacks for the May 24 home "
     "game. Could anyone step up?\n\nCoach Daniels",
     H(11.0)),
    (12, "rivera@buckmanswim.example",
     "Maya — can she swim 100 IM at meet? Reply by Wed",
     "Hi Sarah,\n\nWe have an open lane for the 100 IM Saturday. Maya "
     "would be a strong fit. Could she add it? Reply by Wednesday so I "
     "can finalise.\n\nCoach Rivera",
     H(0.6)),

    # --- medical_reminder (3) ---
    (13, "noreply@mychart.example",
     "Appointment reminder — Maya Lin — Riverbend Family Dental — May 21 3:30pm",
     "This is a 7-day reminder that Maya Lin has a cleaning at Riverbend "
     "Family Dental on May 21 at 3:30pm. Please confirm via the portal.",
     H(0.9)),
    (14, "appointments@cascadeallergy.example",
     "Owen Lin — annual SLIT review — please schedule",
     "Owen's annual sublingual immunotherapy review is overdue. Please "
     "call 503-555-0467 or use the portal to schedule. We have openings "
     "weeks of May 25 and June 1.\n\nCascade Allergy & Asthma",
     H(0.3)),
    (15, "noreply@mychart.example",
     "Owen Lin — annual wellness visit — please schedule",
     "Owen's annual wellness visit is overdue. Recommended within 30 "
     "days. Schedule via mychart or call Bridgeport Pediatrics.",
     H(2.2)),

    # --- medical_result (1) ---
    (16, "noreply@mychart.example",
     "New lab result available — Maya Lin",
     "A new lab result is available in Maya Lin's chart. Please log in to "
     "review. (No action required by the office at this time.)",
     H(1.4)),

    # --- social_invite (3) ---
    (17, "jen.k@example",
     "Mara is turning 10!! Saturday May 23 2-4pm",
     "Hi Sarah!! Mara would LOVE for Maya to come to her party Sat May 23, "
     "2-4pm at our place. Pizza, cake, water balloons. Pickup at 4. RSVP "
     "by Wednesday if possible? xx Jen",
     H(0.4)),
    (18, "tyler.party@example",
     "Tyler's bday — soccer + pizza — May 17",
     "Hi! Tyler's birthday party is Sunday May 17, 1-3pm at Westmoreland "
     "Park (soccer field 2) then pizza at our place. Owen welcome. Drop "
     "off / stay, whatever works. Let me know!\n\nChris",
     H(1.2)),
    (19, "events@portland-childrens-museum.example",
     "Members preview night — Saturday May 23",
     "Members are invited to a preview night at the new exhibit on "
     "Saturday May 23 from 5-7pm.",
     H(2.6)),

    # --- household_bill (3) ---
    (20, "billing@pge.example",
     "Your PGE statement is ready — $147.22",
     "Your electricity statement is ready. Amount due: $147.22. Auto-pay "
     "is on; no action required.",
     H(1.6)),
    (21, "noreply@hellofresh.example",
     "Your HelloFresh order will ship Monday — $128.00",
     "Your HelloFresh subscription will charge $128.00 and ship Monday "
     "May 18. Manage your subscription at hellofresh.com.",
     H(0.8)),
    (22, "alerts@chase.example",
     "Unusual activity on card ending 4421 — $349.00 at LiveScan Pro",
     "We noticed an unusual charge on the card ending 4421: $349.00 at "
     "LiveScan Pro on May 8. If this was you, no action needed. If not, "
     "reply STOP or open the app.",
     H(0.5)),

    # --- household_subscription (2) ---
    (23, "support@disneyplus.example",
     "Your Disney+ bundle renews May 22 — $14.99",
     "Your Disney+ bundle subscription renews on May 22 for $14.99. "
     "Manage in your account settings.",
     H(0.6)),
    (24, "subscriptions@nytimes.example",
     "Your introductory rate ends — full price begins June 1 ($25/mo)",
     "Your $4/month introductory rate ends June 1, after which you'll be "
     "charged $25/month. Manage your subscription anytime.",
     H(2.0)),

    # --- family_message (3) ---
    (25, "linh.lin@example",
     "Sunday lunch — bring Owen's old printer?",
     "Sarah, I tried to print the bank statement again and I can't make it "
     "work. Maybe Owen can fix? Also I forgot to take my pill yesterday "
     "morning — third time this week. Will see you Sunday. xo Mom",
     H(0.9)),
    (26, "joanna.lin@example",
     "Mom's pill thing — should we set something up?",
     "She mentioned the missed pill thing to me too. I think it's time. "
     "Can we talk this weekend? Maybe a pillbox + a routine reminder? "
     "Joanna",
     H(0.7)),
    (27, "priya.r@example",
     "checking in — long time",
     "Hey friend, it's been a while. I know things are full — no pressure "
     "to write back fast. Just wanted to say hi and that I miss you. "
     "xo Priya",
     H(56.0)),

    # --- junk (3) ---
    (28, "deals@bigboxstore.example",
     "Mother's Day — 24h flash sale",
     "Save 30% on home goods this weekend only.",
     H(2.9)),
    (29, "newsletter@parentinghacks.example",
     "10 hacks for school mornings",
     "Number 7 will surprise you.",
     H(3.4)),
    (30, "alerts@neighborapp.example",
     "🚨 Suspicious car on Maple St",
     "A neighbor reported a slow-moving white sedan on Maple St yesterday "
     "evening.",
     H(2.1)),
]


def install() -> int:
    written = 0
    for idx, sender, subject, body, recv in EMAILS:
        p = write(idx, sender, subject, body, recv)
        if p.exists():
            written += 1
    return written


if __name__ == "__main__":
    n = install()
    print(f"installed {n} eml files into {DROP}")
