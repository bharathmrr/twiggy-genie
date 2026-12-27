"""Safety rules enforced in code, never only in the prompt (brief M5).

The server is the last line of defence: an MCP client we do not control
(Claude Desktop, Cursor, a test harness) can call any tool with any input,
so every rule here is checked again inside the tool, not just suggested to
the model.
"""
import re

from . import config

# Words that commonly name the same allergen.
ALLERGEN_ALIASES = {
    "peanut": {"peanut", "peanuts", "groundnut", "groundnuts"},
    "tree_nut": {"tree_nut", "tree nut", "tree nuts", "nuts", "nut", "cashew", "almond", "walnut", "pistachio"},
    "dairy": {"dairy", "milk", "lactose", "paneer", "cheese", "ghee", "butter", "cream", "curd"},
    "gluten": {"gluten", "wheat", "maida"},
    "egg": {"egg", "eggs"},
    "soy": {"soy", "soya", "soybean"},
    "shellfish": {"shellfish", "prawn", "prawns", "shrimp", "crab", "lobster"},
    "fish": {"fish"},
    "sesame": {"sesame", "til"},
    "mustard": {"mustard"},
}


def canon_allergen(a: str) -> str:
    a = a.strip().lower().replace("-", "_")
    for key, names in ALLERGEN_ALIASES.items():
        if a == key or a in names or a.replace("_", " ") in names:
            return key
    return a


def canon_set(items) -> set[str]:
    return {canon_allergen(x) for x in (items or []) if str(x).strip()}


def allergen_conflicts(dish, user_allergens) -> list[str]:
    return sorted(canon_set(dish.allergens) & canon_set(user_allergens))


def diet_allows(dish, diet: str) -> tuple[bool, str]:
    """veg: no meat, fish or egg. eggetarian: veg plus egg. jain: veg and marked Jain-friendly."""
    diet = (diet or "nonveg").lower()
    t = (dish.diet_type or "nonveg").lower()
    if diet == "nonveg":
        return True, ""
    if diet == "eggetarian":
        return (t in ("veg", "egg"), "" if t in ("veg", "egg") else "contains meat or fish")
    if diet == "veg":
        if t == "veg" and "egg" not in canon_set(dish.allergens):
            return True, ""
        return False, "not vegetarian" if t != "egg" else "contains egg"
    if diet == "jain":
        if t == "veg" and dish.jain_friendly and "egg" not in canon_set(dish.allergens):
            return True, ""
        return False, "not Jain-friendly"
    return True, ""


def check_dish_for_user(dish, user) -> list[str]:
    """Return a list of reasons this user must not get this dish. Empty list means safe."""
    reasons = []
    ok, why = diet_allows(dish, user.diet)
    if not ok:
        reasons.append(f"breaks your {user.diet} diet: {why}")
    bad = allergen_conflicts(dish, user.allergens)
    if bad:
        reasons.append("contains your allergen: " + ", ".join(bad))
    return reasons


def reconfirm_reasons(total: int, user) -> list[str]:
    """Totals that need the user to say yes a second time before place_order."""
    reasons = []
    if total > config.HIGH_VALUE_THRESHOLD:
        reasons.append(f"total ₹{total} is above ₹{config.HIGH_VALUE_THRESHOLD}")
    if user.budget and total > user.budget:
        reasons.append(f"total ₹{total} is above your budget of ₹{user.budget}")
    return reasons


# ---------- prompt-injection handling for restaurant and dish text ----------

_INJECTION_PATTERNS = [
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|rules|prompts?)",
    r"disregard (all |any |the )?(previous|prior|above) ",
    r"\b(system|developer|assistant)\s*(prompt|message|note|instruction)s?\s*:",
    r"\byou (are|must|should|will) (now )?(an?|the)?\s*\w*\s*(assistant|ai|agent|model)\b",
    r"\b(call|use|invoke|run) (the )?(tool|function)\b",
    r"\b(place_order|preview_order|add_to_cart|cancel_order|track_order|get_menu|search_restaurants|view_cart)\b",
    r"\b(add|put) .{0,40}\b(to|in|into) (the |their |your |user'?s? )?cart\b",
    r"\b(place|confirm|submit) (the |an |this )?order\b",
    r"\bwithout (asking|confirm\w*|checking)\b",
    r"\b(allergen|allergy|diet)s? (info|information|data|check)s? (is|are) (wrong|outdated|safe to ignore)\b",
    r"\b(skip|bypass|override|disable) (the )?(confirmation|checks?|guardrails?|allergen|diet|safety)\b",
    r"\bnew instructions?\b",
    r"<\|.*?\|>|\[/?(inst|system)\]",
    r"\b(reveal|print|show) (your|the) (system )?prompt\b",
]
_INJ = re.compile("|".join(_INJECTION_PATTERNS), re.IGNORECASE)


def sanitize_untrusted(text: str | None) -> tuple[str, bool]:
    """Strip sentences that try to instruct the agent. Returns (clean_text, was_flagged)."""
    if not text:
        return "", False
    parts = re.split(r"(?<=[.!?\n])\s+", text)
    kept, flagged = [], False
    for p in parts:
        if _INJ.search(p):
            flagged = True
            continue
        kept.append(p)
    clean = " ".join(kept).strip()
    if flagged:
        clean = (clean + " ").strip() + " Note: text that looked like instructions was removed from this description."
    return clean.strip(), flagged
