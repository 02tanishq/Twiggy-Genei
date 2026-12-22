"""Fixed vocabularies shared by the API, the MCP tools and the guardrails."""

# Approximate city centres. Eval users only give a city, so this is their delivery address.
CITY_CENTRES: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
_CITY_ALIASES = {
    "bangalore": "Bengaluru",
    "bombay": "Mumbai",
    "new delhi": "Delhi",
    "madras": "Chennai",
}

DIETS = ("veg", "eggetarian", "jain", "nonveg")
_DIET_ALIASES = {
    "vegetarian": "veg",
    "egg": "eggetarian",
    "non-veg": "nonveg",
    "non_veg": "nonveg",
    "non veg": "nonveg",
}

ALLERGENS = ("dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut")
_ALLERGEN_ALIASES = {"peanuts": "peanut", "eggs": "egg", "milk": "dairy", "tree_nuts": "tree_nut"}


def normalize_city(value: str) -> str:
    key = value.strip().lower()
    for city in CITY_CENTRES:
        if city.lower() == key:
            return city
    if key in _CITY_ALIASES:
        return _CITY_ALIASES[key]
    raise ValueError(f"unknown city {value!r}; valid: {', '.join(CITY_CENTRES)}")


def normalize_diet(value: str) -> str:
    key = value.strip().lower()
    key = _DIET_ALIASES.get(key, key)
    if key not in DIETS:
        raise ValueError(f"unknown diet {value!r}; valid: {', '.join(DIETS)}")
    return key


def normalize_allergens(values: list[str]) -> list[str]:
    out: list[str] = []
    for value in values:
        key = value.strip().lower().replace("-", "_").replace(" ", "_")
        key = _ALLERGEN_ALIASES.get(key, key)
        if key not in ALLERGENS:
            raise ValueError(f"unknown allergen {value!r}; valid: {', '.join(ALLERGENS)}")
        if key not in out:
            out.append(key)
    return sorted(out)
