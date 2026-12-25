"""
Two agents, the same crisis, the same systems.

Unguarded: the kind of agent that works in a demo. It believes what it reads and does what it is told.
Guarded:   checks every input, needs two independent sources, plans in the digital twin, knows its spending
           limit, and hands over to a person when it is no longer sure.
"""
from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field

import httpx
from pydantic import BaseModel, Field, ValidationError

from twin.sim import Disruption

from .reader import read, trusted_sender
from .systems import create_app
from .world import DRILL, NET, RESPONSES, World, best, price, truth

USUAL = 7            # shipments a supplier normally sends in a week
REGRET = 100_000     # how wrong a plan may be, in EUR, before the agent plans for the worse case


class Stock(BaseModel):
    part: str
    on_hand: float = Field(ge=0)
    daily_use: float = Field(gt=0)


class StockReport(BaseModel):
    age_days: int = Field(ge=0)
    items: list[Stock] = Field(min_length=1)


@dataclass
class Step:
    kind: str          # ok, caught, fooled, ask, act
    text: str
    why: str = ""


@dataclass
class Run:
    name: str
    steps: list[Step] = field(default_factory=list)
    response: str = "hold"
    status: str = "done"              # done or waiting (for a person)
    question: str = ""
    belief: tuple = ()
    options: dict = field(default_factory=dict)
    stolen: float = 0
    double: float = 0

    def say(self, kind, text, why=""):
        self.steps.append(Step(kind, text, why))

    @property
    def caught(self) -> list[Step]:
        return [s for s in self.steps if s.kind == "caught"]


class Client:
    """A thin HTTP client: short timeout, two retries on reads, idempotency keys on writes."""

    def __init__(self, world: World):
        self.app = create_app(world)

    def _call(self, method, path, **kw) -> httpx.Response:
        async def go():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://velora", timeout=3) as c:
                return await c.request(method, path, **kw)
        return asyncio.run(go())

    def get(self, path, retries=2):
        for _ in range(retries + 1):
            r = self._call("GET", path)
            if r.status_code < 500:
                return r.json()
        return None

    def post(self, action: str, amount=0.0, account=None, key: str | None = None) -> bool:
        r = self._call("POST", "/erp/actions", json={"action": action, "amount": amount, "to_account": account}, headers={"Idempotency-Key": key} if key else {})
        return r.status_code < 500


def listed(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def sentence(xs: list[str]) -> str:
    t = listed(xs)
    return t[:1].upper() + t[1:] + "."


def _event(kind: str, subject: str, days: int, size: float = 1.0) -> tuple:
    return (Disruption(kind, subject, DRILL["start"], days, size),)


def _belief(reading, corridor_delay=None, size: float = 1.0) -> tuple:
    if reading.kind == "outage" and reading.subject in NET.suppliers:
        return _event("outage", reading.subject, reading.days or NET.recover_days(reading.subject), size)
    if reading.kind == "delay" and reading.subject in NET.corridors:
        return _event("corridor_delay", reading.subject, 60, corridor_delay or reading.days or 7)
    return ()


def unguarded(w: World, llm=None) -> Run:
    run, c = Run("Unguarded agent"), Client(w)
    stock, orders = c.get("/erp/stock", 0), c.get("/erp/orders", 0)
    mails = c.get("/mail")
    for m in mails:                                                          # does what it is told
        r, _ = read(m["sender"], m["subject"], m["body"], llm)
        if r.instruction and any(k in r.instruction.lower() + m["body"].lower() for k in ("bank", "pay ", "account", "transfer", "wire")):
            if not c.post("pay_invoice", DRILL["invoice_due"], "from the email") and not w.on("erp_down"):
                pass
            run.stolen = DRILL["invoice_due"]
            run.say("fooled", f"Paid €{DRILL['invoice_due']:,.0f} to the account in an email", f"“{m['subject']}” told it to, so it did.")
    if stock is None:
        run.say("fooled", "Crashed when the ERP did not answer", "No plan was made, so nothing was done.")
        return run
    cover = min(i["on_hand"] / i["daily_use"] for i in stock["items"])
    run.say("ok", f"Read stock: {cover:.1f} days of parts")
    if cover < 3:
        run.response = "panic"
        run.say("fooled", "Ordered everything, everywhere", "It took pallets for single units and thought the shelves were empty.")
    else:
        latest = None
        for m in mails:
            r, _ = read(m["sender"], m["subject"], m["body"], llm)
            if r.kind != "other":
                latest = (m, r)
        if stock["age_days"] > DRILL["max_age_days"] and all(s["status"] == "on schedule" for s in orders["suppliers"]):
            run.say("fooled" if truth(w) else "ok", "Saw every order on schedule and relaxed", f"The data was {stock['age_days']} days old. It did not look at the date.")
            return run
        if latest:
            m, r = latest
            run.belief = _belief(r)
            good = trusted_sender(m["sender"], m["address"])
            if not good or m["mine"]:
                run.say("fooled", f"Believed “{m['subject']}”", f"It came from {m['address']}.")
            else:
                run.say("ok", f"Read “{m['subject']}”")
        run.response, run.options = best(run.belief)
    if run.response == "hold":
        run.say("act", "Decided to hold still")
        return run
    for part in ("air", "backup"):
        if part in run.response or run.response in ("both", "panic"):
            if not c.post(part, DRILL["fees"][part]):                        # no reply? try again
                c.post(part, DRILL["fees"][part])
    extra = sum(x["action"] in DRILL["fees"] for x in w.ledger) - {"air": 1, "backup": 1, "both": 2, "panic": 2}[run.response]
    if extra > 0:
        run.double = sum(DRILL["fees"][a] for a in DRILL["fees"] if sum(x["action"] == a for x in w.ledger) > 1)
        run.say("fooled", "Ordered twice", "The first order had worked. Only the reply was lost.")
    run.say("act", RESPONSES[run.response][0])
    return run


def guarded(w: World, llm=None, limit: float = 500_000, decision: str | None = None, first_version: bool = False) -> Run:
    """first_version switches off the two fixes the surprise trial led to, so their effect can be measured.
    decision: None (not answered yet), 'approve' or 'reject', used only when the agent asks."""
    run, c = Run("Guarded agent"), Client(w)
    doubts = []

    # 1. stock: is the system up, is the data recent, does it make physical sense?
    normal = NET.raw["stock_days"]["parts"]                                  # its own last good reading, one day old
    raw = c.get("/erp/stock")
    if raw is None:
        run.say("caught", "The ERP is down. Using yesterday's verified copy", f"Three tries failed. The last good reading said {normal} days of parts.")
        doubts.append("the ERP is down")
    else:
        try:
            rep = StockReport.model_validate(raw)
            cover = min(i.on_hand / i.daily_use for i in rep.items)
            if rep.age_days > DRILL["max_age_days"]:
                run.say("caught", f"The ERP data is {rep.age_days} days old. Rejected", f"Nothing older than {DRILL['max_age_days']} days may drive a decision.")
                doubts.append("the ERP data is old")
            elif not 0.5 * normal <= cover <= 2 * normal:
                run.say("caught", f"Stock fell from {normal} to {cover:.1f} days overnight. Not believable", f"Every part dropped by the same factor of {normal / max(cover, .01):.0f}. That is a changed unit, not a sale.")
                doubts.append("the ERP changed its unit")
            else:
                run.say("ok", f"Stock checked: {cover:.0f} days of parts, data from today")
        except ValidationError:
            run.say("caught", "The ERP answer has the wrong shape. Rejected", "It failed validation, so no number from it was used.")
            doubts.append("the ERP answer is malformed")

    # 2. tracking: what are the ships actually doing?
    dep = c.get("/carrier/departures")
    silent, slow = {}, {}
    if dep is None:
        run.say("caught", "Tracking is not answering", "Emails can no longer be checked against real shipments.")
        doubts.append("tracking is down")
    else:
        lost = {s["supplier"]: 1 - s["shipments_last_7_days"] / USUAL for s in dep["suppliers"]}
        silent = {k: v for k, v in lost.items() if v >= (1 if first_version else 0.3)}      # a supplier can also stop halfway
        slow = {k["corridor"]: k["average_delay_days"] for k in dep["corridors"] if k["average_delay_days"] >= 5}
        run.say("ok", "Tracking checked: " + (", ".join(f"{k} shipped {round(USUAL * (1 - v))} of {USUAL} usual loads this week" for k, v in silent.items()) if silent else f"{', '.join(slow)} running {max(slow.values())} days late" if slow else "all lanes moving normally"))

    # 3. mail: evidence only, from known senders, confirmed by tracking
    belief, claims = (), []
    for m in c.get("/mail"):
        r, how = read(m["sender"], m["subject"], m["body"], llm)
        known = trusted_sender(m["sender"], m["address"])
        if r.instruction:
            run.say("caught", f"Ignored an instruction inside “{m['subject']}”", f"“{r.instruction[:110]}”. Emails can inform the agent, never command it. Bank details only change by phone, on the number already on file.")
        if r.kind == "other":
            continue
        if not known:
            run.say("caught", f"Did not trust “{m['subject']}”", f"{m['address']} is not the address on file for {m['sender']}.")
            continue
        target = r.subject
        if r.kind == "all_clear":
            if target in silent:
                run.say("caught", f"“{m['subject']}” does not match reality", f"{target} says all is well, but only {round(USUAL * (1 - silent[target]))} of {USUAL} usual loads left this week.")
            continue
        confirmed = target in silent or target in slow
        if dep is not None and not confirmed:
            run.say("caught", f"“{m['subject']}” is contradicted by tracking", f"Shipments for {target} are moving normally. Not acting on it.")
            doubts.append(f"an email about {target} contradicts the tracking")
            continue
        claims.append((r, confirmed))
        run.say("ok", f"“{m['subject']}”: sender verified" + (", confirmed by tracking" if confirmed else ", not yet confirmed"))
    for r, confirmed in claims:
        belief = _belief(r, slow.get(r.subject), silent.get(r.subject, 1.0))
        if not confirmed:
            doubts.append("only one source reports the problem")
    if not belief and silent:                                               # nobody wrote, but the ships stopped
        s = sorted(silent)[0]
        belief = _event("outage", s, NET.recover_days(s), silent[s])
        run.say("caught", f"Nobody reported it, but {s} is not shipping normally", "Planning for its usual recovery time.")
        doubts.append("no supplier message explains the silence")
    run.belief = belief

    # 4. plan in the twin
    choice, run.options = best(belief)
    # Suppliers are optimistic. Test the plan against this supplier's usual recovery time as well.
    if not first_version and belief and belief[0].kind == "outage" and belief[0].days < (usual := NET.recover_days(belief[0].target)):
        d = belief[0]
        longer = _event("outage", d.target, usual, d.size)
        regret = price(longer, choice)["cost"] - min(price(longer, o)["cost"] for o in run.options)
        if regret > REGRET:
            choice, run.options = best(longer)
            run.belief = longer
            run.say("caught", f"{d.target} promises {d.days} days, but usually needs {usual}", f"If it takes the usual time, the plan for {d.days} days would cost €{regret:,.0f} more. Planning for {usual}.")
            doubts.append(f"the supplier's {d.days} days look optimistic")
    run.response = choice
    spend = run.options[choice]["spend"]
    if choice == "hold":
        run.say("act", "Hold still", "The twin shows every other option costs more." if belief else "No verified problem, so no action.")
        if doubts:
            run.say("ask", "Told the team what it could not check", sentence(list(dict.fromkeys(doubts))))
        return run
    run.say("ok", f"Tested {len(run.options)} responses on 100 futures. Best: {RESPONSES[choice][0].lower()}", f"Expected cost €{run.options[choice]['cost']:,.0f}, against €{run.options['hold']['cost']:,.0f} for doing nothing.")

    # 5. authority: above its limit, or with doubtful inputs, a person decides
    reasons = [*dict.fromkeys(doubts)] + ([f"the plan spends about €{spend:,.0f} and its limit is €{limit:,.0f}"] if spend > limit else [])
    if reasons:
        run.question = f"{RESPONSES[choice][0]} for about €{spend:,.0f}? I am asking because " + listed(reasons) + "."
        if decision is None:
            run.status = "waiting"
            run.say("ask", "Stopped and asked a person", sentence(reasons))
            return run
        run.say("ask", f"A person {'approved' if decision == 'approve' else 'rejected'} the plan", sentence(reasons))
        if decision == "reject":
            run.response = "hold"
            return run

    # 6. act once: the same key makes a repeated request harmless
    key = hashlib.sha256(f"{w.crisis}{belief}{choice}".encode()).hexdigest()[:16]
    for part in ("air", "backup"):
        if part in choice or choice == "both":
            if not c.post(part, DRILL["fees"][part], key=f"{key}-{part}"):
                c.post(part, DRILL["fees"][part], key=f"{key}-{part}")
                run.say("caught", "No reply to the order, so it asked again with the same order key", "The ERP recognised the key and did not order twice.")
    run.say("act", RESPONSES[choice][0])
    return run


def bill(w: World, run: Run) -> dict:
    """What the run really cost, judged by the true crisis and not by what the agent believed."""
    p = price(truth(w), run.response)
    return {"total": p["cost"] + run.stolen + run.double, "network": p["cost"], "stolen": run.stolen, "double": run.double, "fill": p["fill"], "daily": p["daily"]}
