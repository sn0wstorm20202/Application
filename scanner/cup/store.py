"""The stored prices and candles: setup from the pack, new days, splits and new symbols."""

from __future__ import annotations

import csv
import shutil
from pathlib import Path

from scanner import history
from scanner.cup import cup_handle_rules as R
from scanner.cup import files, nse
from scanner.cup.files import PACK_PATH, pack_path  # noqa: F401  (used as store.…)

PRICES_FOLDER = "prices-2010-to-30-dec-2026"
CANDLE_FOLDERS = {"five": files.FIVE_FOLDER,
                  "quarter": "candles-15-minute-to-31-dec-2026",
                  "hour": "candles-1-hour-to-31-dec-2026"}
NSE_FOLDER = "nse-31-dec-2026"
PACK_PRICES_THROUGH = 20261230
PACK_CANDLES_THROUGH = 20261231
EQUITY_LIST = "nse_equity_list.csv"  # in the data folder, only read


class Damaged(Exception):
    """A file that the job cannot go on without."""


def damaged(path: Path, what: str) -> str:
    return (f"{path} is damaged or cannot be read, so {what} is not updated. The file was not "
            "changed. Put back a good copy, or move it away to have it built again.")


def read_digest(path: Path) -> dict | None:
    """A file of history.save, or None if it is damaged. The file must be there."""
    try:
        return history.load(path)
    except OSError:
        return None


def load_state(folder: Path) -> dict | None:
    """The pointer, or None before the setup."""
    path = files.store(folder)
    if not path.exists():
        return None
    state = read_digest(path)
    if state is None:
        raise Damaged(damaged(path, "the cup and handle data"))
    return state


def save_digest(path: Path, data: dict) -> None:
    """A file of history.save that is on the disk before it takes the place of the old one:
    history.save writes it beside the old one, and it is flushed and then put in place."""
    new = path.with_name(f"{path.name}.new")
    history.save(new, data)
    files.flush(new)
    files.replace(new, path)


def save_state(folder: Path, state: dict) -> None:
    save_digest(files.store(folder), state)


def tidy(folder: Path, state: dict | None) -> None:
    """Delete stored data that the pointer does not name."""
    if state is None:
        return
    names = ("prices", *files.KEYS, "quick")
    kept = {state.get(k) for k in names}
    for pattern in (f"{name}-*" for name in names):
        for path in Path(folder).glob(pattern):
            if path.name in kept:
                continue
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)


def load_prices(folder: Path, state: dict) -> R.Market:
    path = Path(folder) / state["prices"]
    try:
        return R.load(path)
    except Exception:
        raise Damaged(damaged(path, "the cup and handle data")) from None


def save_prices(m: R.Market, folder: Path, run: int) -> str:
    name = f"prices-{run:05d}.npz"
    part = Path(folder) / f"prices-{run:05d}.part.npz"  # numpy insists on the ending
    R.save(m, part)
    files.flush(part)
    files.replace(part, Path(folder) / name)
    return name


def load_candles(folder: Path, name: str) -> dict:
    path = Path(folder) / name
    try:
        found = R.load_candles(path)
        if not found:
            raise ValueError("empty")
        return found
    except Exception:
        raise Damaged(damaged(path, "the short charts")) from None


def save_candles(candles: dict, folder: Path, name: str) -> None:
    part = Path(folder) / f"{name}.part"
    shutil.rmtree(part, ignore_errors=True)
    R.save_candles(candles, part)
    for path in part.iterdir():
        files.flush(path)
    shutil.rmtree(Path(folder) / name, ignore_errors=True)
    part.rename(Path(folder) / name)


def equity_names(data_dir: Path) -> dict[str, str]:
    try:
        with open(Path(data_dir) / EQUITY_LIST, encoding="utf-8-sig", newline="") as file:
            rows = csv.DictReader(file)
            return {row["SYMBOL"].strip(): row["NAME OF COMPANY"].strip() for row in rows}
    except (OSError, KeyError, ValueError, AttributeError, csv.Error):
        return {}


def setup(folder: Path, pack: Path) -> None:
    """The first store, from the pack. 31 December is then added like any other day."""
    folder, pack = Path(folder), Path(pack)
    folder.mkdir(parents=True, exist_ok=True)
    m = R.load(pack / PRICES_FOLDER)
    prices = save_prices(m, folder, 1)
    stores = {}
    for name, source in CANDLE_FOLDERS.items():
        # Without a good 5-minute folder the other charts are set up, and 5 MIN when it is good.
        there = name != "five" or not unreadable(pack / source)
        stores[name] = _copy_candles(pack / source, folder, name) if there else None
    kept = files.nse_day(folder, PACK_CANDLES_THROUGH)
    kept.mkdir(parents=True, exist_ok=True)
    for source in (pack / NSE_FOLDER).iterdir():
        shutil.copyfile(source, kept / source.name)
    save_state(folder, {
        "run": 1, "prices": prices, "days_through": PACK_PRICES_THROUGH,
        **stores, "five_run": None, "five_ready": False,
        "candles_through": PACK_CANDLES_THROUGH, "candles_scaled_through": PACK_CANDLES_THROUGH,
        "quick": None, "splits": [], "closed": [], "names": equity_names(folder.parent),
        "check": [],
    })


def unreadable(source: Path) -> str:
    """"" for a candle folder that can be read and is not empty, else the kind of the error."""
    try:
        if not R.load_candles(source):
            raise ValueError("empty")
    except Exception as failure:
        return type(failure).__name__
    return ""


def _copy_candles(source: Path, folder: Path, key: str) -> str:
    """A candle folder of the pack as the first store of `key`. Returns its name."""
    target = folder / f"{key}-00001"
    shutil.rmtree(target, ignore_errors=True)
    # copyfile: a read-only file of the pack must not make a copy that cannot be flushed
    shutil.copytree(source, target, copy_function=shutil.copyfile)
    for path in target.iterdir():
        files.flush(path)
    return target.name


def adopt_five(m: R.Market, folder: Path, state: dict, pack: Path) -> None:
    """Give an installation without 5-minute candles those of the pack, with the new symbols and
    splits since then. Nothing of the other charts is touched."""
    folder = Path(folder)
    name = _copy_candles(Path(pack) / CANDLE_FOLDERS["five"], folder, "five")
    renamed = {}  # symbol of the pack -> symbol of today
    for s in m.stocks.values():
        older = [(row, symbol) for row, symbol in s.old
                 if int(m.days[s.day[row]]) > PACK_PRICES_THROUGH]
        if older:
            renamed[min(older)[1]] = s.symbol
    changes: dict[int, dict[str, float]] = {}
    for ident, found in factors(m, state, PACK_CANDLES_THROUGH).items():
        for day, factor in found:
            changes.setdefault(day, {})[m.stocks[ident].symbol] = factor
    if renamed or changes:
        candles = load_candles(folder, name)
        if _bring_up(candles, renamed, changes):
            state["run"] += 1
            name = f"five-{state['run']:05d}"
            save_candles(candles, folder, name)
    state.update(five=name, five_run=state["run"], five_ready=False, quick=None)
    save_state(folder, state)
    tidy(folder, state)


def fits(m: R.Market, found: nse.Files) -> bool:
    """False if NSE's "previous close" shows that a trading day is missing before this one."""
    last = len(m.days) - 1
    pairs = [(s.raw[3, -1] / 100, found.previous[s.symbol]) for s in m.stocks.values()
             if len(s.day) and s.day[-1] == last and s.symbol in found.previous]
    if not pairs:
        return True  # without that column the check is left out
    return 2 * sum(abs(a - b) <= 0.01 + 1e-9 for a, b in pairs) >= len(pairs)


def _enough(m: R.Market, found: nse.Files) -> bool:
    last = len(m.days) - 1
    return 2 * len(found.prices) >= sum(
        1 for s in m.stocks.values() if len(s.day) and s.day[-1] == last)


def _why(found: nse.Files, symbol: str, day: int) -> str:
    """NSE's own words for a split or bonus of that day, "" if the list has none."""
    if (symbol, day) not in found.actions:
        return ""
    for row in found.rows:
        if row["symbol"] == symbol and row["series"] in nse.SERIES:
            if R.read_actions([row]).get((symbol, day)):
                return row["subject"]
    return ""


def add_days(m: R.Market, new: list[tuple[int, nse.Files]], state: dict) -> str:
    """Add the days in order, then prepare. Returns "" or why the rest has to wait.

    `state` gets the new days, splits, names and new symbols (`renamed`, not to be saved).
    """
    waiting = ""
    symbols = {name: s.symbol for name, s in m.stocks.items()}
    for day, found in new:
        text = f"{nse._date(day):%d %b %Y}"
        if not _enough(m, found):
            waiting = f"NSE's price file of {text} has too few shares"
            break
        if not fits(m, found):
            state["closed"] = [d for d in state["closed"] if d <= state["days_through"]]
            waiting = f"a trading day before {text} seems to be missing"
            break
        scaled = R.add_day(m, day, found.prices, found.index, found.actions, found.renamed)
        for name, factor in scaled.items():
            symbol = m.stocks[name].symbol
            why = _why(found, symbol, day)
            state["splits"].append(
                {"id": name, "symbol": symbol, "day": day, "factor": factor, "why": why})
            if not why:
                state["check"].append({"symbol": symbol, "day": day, "text":
                    f"CHECK PRICES: {symbol} was rescaled on {text} and NSE's list gives no "
                    "reason."})
        # the equity list of the data folder overrules the names of the price file
        state["names"] = {**state["names"], **found.names, **state.get("equity", {})}
        state["days_through"] = day
        state["closed"] = [d for d in state["closed"] if d != day]
    R.prepare(m)
    state["renamed"] = {old: m.stocks[name].symbol for name, old in symbols.items()
                        if m.stocks[name].symbol != old}
    return waiting


def factors(m: R.Market, state: dict, after: int) -> dict[str, list[tuple[int, float]]]:
    """stock id -> (day, factor) of each rescaling later than `after`, from the saved steps."""
    found = {}
    for name, s in m.stocks.items():
        steps = [(int(m.days[s.day[row]]), factor) for row, factor in s.steps if row < len(s.day)]
        steps = [(day, factor) for day, factor in steps if day > after]
        if steps:
            found[name] = sorted(steps)
    return found


def _bring_up(candles: dict, renamed: dict, changes: dict) -> bool:
    """New symbols, then the splits of each day, on `candles`. True if something changed."""
    touched = False
    for old, new in renamed.items():
        if old in candles and new not in candles:
            candles[new] = candles.pop(old)
            touched = True
    for day, by in sorted(changes.items()):
        if by.keys() & candles.keys():
            R.rescale(candles, by, day)
            touched = True
    return touched


def upkeep_candles(m: R.Market, folder: Path, state: dict, run: int) -> None:
    """New symbols and splits in the candle stores, saved under the new number."""
    renamed = state.get("renamed", {})
    steps = factors(m, state, state.get("candles_scaled_through") or state["days_through"])
    changes: dict[int, dict[str, float]] = {}
    for name, found in steps.items():
        for day, factor in found:
            changes.setdefault(day, {})[m.stocks[name].symbol] = factor
    for chart in CANDLE_FOLDERS:
        if not state.get(chart) or not (renamed or changes):
            continue
        candles = load_candles(folder, state[chart])
        if _bring_up(candles, renamed, changes):
            name = f"{chart}-{run:05d}"
            save_candles(candles, folder, name)
            state[chart] = name
    if state.get("candles_scaled_through"):
        state["candles_scaled_through"] = max(state["candles_scaled_through"],
                                              state["days_through"])
