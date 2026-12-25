"""One implementation per tool. MCP registers these; the REST API and Genie reuse them.

Every handler gets the user from the bearer token (never from arguments), and every rule that
protects the user (allergen, diet, open, confirmation, acks) is enforced here, so it holds for
any client.
"""

import hashlib
import math
import re
import uuid
from collections import defaultdict
from datetime import timedelta
from difflib import SequenceMatcher, get_close_matches

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import (
    Cart,
    CartItem,
    Confirmation,
    Dish,
    Order,
    Restaurant,
    User,
    as_utc,
    utcnow,
)
from app.domain import normalize_city
from app.services.eta import road_km, travel_minutes
from app.services.hours import first_opening, now_ist, open_now, opens_at
from app.services.orders import CANCELLABLE, elapsed_minutes, milestones, order_status
from app.tools.errors import TwiggyError
from app.tools.guardrails import (
    ACK_HIGH_VALUE,
    assert_dish_safe,
    assert_open,
    dish_conflicts,
    required_acks,
)
from app.tools.schemas import (
    CancelResult,
    CartView,
    DishSummary,
    LineItem,
    Menu,
    MenuDish,
    OrderPreview,
    OrderTracking,
    PlacedOrder,
    RestaurantResult,
    SearchResult,
    TimelineStep,
)

MAX_QTY = 20
DISHES_PER_RESULT = 5
FAR_KM = 25  # warn when the restaurant is this far from the delivery address
NAME_LIKE = 0.6  # fuzzy name similarity that means "the user named this restaurant"
STOPWORDS = {
    "a", "an", "and", "any", "best", "breakfast", "cheap", "dinner", "dish", "dishes", "food",
    "for", "free", "from", "get", "give", "good", "jain", "light", "lunch", "meal", "me", "mild",
    "nice", "non", "one", "order", "please", "restaurant", "some", "something", "spicy", "the",
    "two", "under", "veg", "vegetarian", "want", "with", "without",
}  # fmt: skip


# ---------- lookups ----------


def _restaurant(db: Session, restaurant_id: str) -> Restaurant:
    restaurant = db.get(Restaurant, restaurant_id.strip().upper())
    if restaurant is None:
        raise TwiggyError(
            "NOT_FOUND",
            f"No restaurant with id {restaurant_id!r}. Use search_restaurants to find ids.",
            {"restaurant_id": restaurant_id},
        )
    return restaurant


def _dish(db: Session, dish_id: str) -> Dish:
    dish = db.get(Dish, dish_id.strip().upper())
    if dish is None:
        raise TwiggyError(
            "NOT_FOUND",
            f"No dish with id {dish_id!r}. Use get_menu to find ids.",
            {"dish_id": dish_id},
        )
    return dish


def _travel(restaurant: Restaurant, user: User) -> int:
    return travel_minutes(user.lat, user.lng, restaurant.lat, restaurant.lng)


def _distance(restaurant: Restaurant, user: User) -> float:
    return round(road_km(user.lat, user.lng, restaurant.lat, restaurant.lng), 1)


def _safe_alternatives(db: Session, dish: Dish, user: User, limit: int = 3) -> list[dict]:
    """Safe dishes from the same restaurant: similar name first, then similar spice, rating."""
    words = set(dish.name.lower().split())
    others = db.scalars(select(Dish).where(Dish.restaurant_id == dish.restaurant_id)).all()
    safe = [d for d in others if d.id != dish.id and not dish_conflicts(d, user)]
    safe.sort(
        key=lambda d: (
            -len(words & set(d.name.lower().split())),
            abs(d.spice_level - dish.spice_level),
            -d.rating,
        )
    )
    return [
        {"dish_id": d.id, "name": d.name, "price": d.price, "spice_level": d.spice_level}
        for d in safe[:limit]
    ]


# ---------- search ----------


def _tokens(query: str | None) -> list[str]:
    words = re.findall(r"[a-z]+", (query or "").lower())
    out = []
    for w in words:
        if len(w) < 3 or w in STOPWORDS:
            continue
        w = w[:-1] if len(w) > 3 and w.endswith("s") else w  # biryanis -> biryani
        if w not in out:
            out.append(w)
    return out


_menu_words: list[str] | None = None
SPELLINGS = {"jamoon": "jamun", "jamon": "jamun", "rasmalaai": "rasmalai", "biriani": "biryani"}


def _spell(db: Session, tokens: list[str]) -> tuple[list[str], list[str]]:
    """Snap misspelt query words to the closest word on the menu ("panner" -> "paneer",
    "biriyani" -> "biryani"). Words already found in a dish, restaurant or cuisine name are
    kept as they are; a correction needs 0.8 similarity, so unrelated words stay untouched."""
    global _menu_words
    if _menu_words is None:
        names = [*db.scalars(select(Dish.name)), *db.scalars(select(Restaurant.name))]
        names += list(db.scalars(select(Restaurant.cuisine)))
        _menu_words = sorted(
            {w for n in names for w in re.findall(r"[a-z]+", n.lower()) if len(w) > 2}
        )
    fixed, notes = [], []
    for token in tokens:
        if token in SPELLINGS:  # common Indian spellings too far from the menu's for fuzziness
            fixed.append(SPELLINGS[token])
            notes.append(f"{SPELLINGS[token]} (searched: {token})")
            continue
        if any(token in word for word in _menu_words):
            fixed.append(token)
            continue
        match = get_close_matches(token, _menu_words, n=1, cutoff=0.8)
        fixed.append(match[0] if match else token)
        if match:
            notes.append(f"{match[0]} (searched: {token})")
    return fixed, notes


def _hits(tokens: list[str], text: str) -> int:
    text = text.lower()
    return sum(t in text for t in tokens)


def search_restaurants(
    db: Session,
    user: User,
    query: str | None = None,
    cuisine: str | None = None,
    veg_only: bool = False,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    city: str | None = None,
    open_only: bool = True,
    limit: int = 10,
) -> SearchResult:
    try:
        city_name = normalize_city(city) if city else user.city
    except ValueError as e:
        raise TwiggyError("NOT_FOUND", str(e), {"city": city}) from None

    # Open now: is_open, and within its opening hours (India time).
    in_city = db.scalars(select(Restaurant).where(Restaurant.city == city_name)).all()
    at = now_ist()
    if open_only and in_city and not any(open_now(r, at) for r in in_city):
        first = first_opening(in_city, at)
        note = f"Every restaurant in {city_name} is closed now ({at:%H:%M} IST)."
        note += f" The first opens at {first} IST." if first else ""
        asked = (query or "").lower().strip()
        if closed := next((r for r in in_city if asked and asked in r.name.lower()), None):
            if not closed.is_open:  # not "opens at 10:00": it can't take orders at any hour
                note += f" {closed.name} is closed and can't take orders."
        return SearchResult(city=city_name, count=0, restaurants=[], note=note)
    restaurants = [
        r
        for r in in_city
        if (open_now(r, at) or not open_only)
        and (min_rating is None or r.rating >= min_rating)
        and (not cuisine or cuisine.lower() in r.cuisine.lower())
    ]
    dishes_by_restaurant: dict[str, list[Dish]] = defaultdict(list)
    ids = [r.id for r in restaurants]
    for d in db.scalars(select(Dish).where(Dish.restaurant_id.in_(ids))).all():
        dishes_by_restaurant[d.restaurant_id].append(d)

    def dish_ok(d: Dish, travel: int) -> bool:
        return not (
            dish_conflicts(d, user)
            or (veg_only and d.veg_type != "veg")
            or (max_price is not None and d.price > max_price)
            or (min_spice is not None and d.spice_level < min_spice)
            or (max_spice is not None and d.spice_level > max_spice)
            or (max_eta_minutes is not None and d.prep_minutes + travel > max_eta_minutes)
        )

    q = (query or "").lower().strip()

    def name_score(r: Restaurant) -> float:
        """1.0 if the query is in the name, else fuzzy similarity if it looks like this name."""
        if q in r.name.lower():
            return 1.0
        score = SequenceMatcher(None, q, r.name.lower()).ratio()
        return score if score >= NAME_LIKE else 0.0

    blocked = 0  # restaurants that match the query but have nothing safe for this user

    def rank(tokens: list[str]) -> list[tuple[float, RestaurantResult]]:
        nonlocal blocked
        ranked = []
        for r in restaurants:
            travel = _travel(r, user)
            safe = [d for d in dishes_by_restaurant[r.id] if dish_ok(d, travel)]
            by_name = name_score(r) if tokens else 0.0
            if tokens:
                place_hits = _hits(tokens, f"{r.name} {r.cuisine}")
                dish_hits = {d.id: _hits(tokens, d.name) for d in safe}
                if not (by_name or place_hits):
                    safe = [d for d in safe if dish_hits[d.id]]  # only dishes that match
                relevance = max(by_name, 0.9 * max([place_hits, *dish_hits.values()]) / len(tokens))
                if relevance == 0:
                    if any(_hits(tokens, d.name) for d in dishes_by_restaurant[r.id]):
                        blocked += 1
                    continue
                safe.sort(key=lambda d: (-dish_hits[d.id], -d.rating))
            else:
                relevance = 0.0
                safe.sort(key=lambda d: -d.rating)
            if not safe and not by_name:
                blocked += bool(tokens)
                continue  # nothing this user can eat that fits the filters
            preps = [d.prep_minutes for d in safe or dishes_by_restaurant[r.id]]
            result = RestaurantResult(
                restaurant_id=r.id,
                name=r.name,
                city=r.city,
                cuisine=r.cuisine,
                rating=r.rating,
                price_band=r.price_band,
                is_open=open_now(r, at),
                open_hours=r.open_hours,
                distance_km=_distance(r, user),
                eta_minutes=min(preps, default=0) + travel,
                description=r.description_safe,
                matching_safe_dishes=[
                    DishSummary(
                        dish_id=d.id,
                        name=d.name,
                        price=d.price,
                        veg_type=d.veg_type,
                        spice_level=d.spice_level,
                        rating=d.rating,
                        eta_minutes=d.prep_minutes + travel,
                    )
                    for d in safe[:DISHES_PER_RESULT]
                ],
            )
            ranked.append((relevance, result))
        ranked.sort(key=lambda x: (-x[0], -x[1].rating, x[1].eta_minutes))
        return ranked

    # A restaurant's exact name ("Dosa Junction 7") means that restaurant only: similar names
    # next to it ("Dosa Junction 97") only invite a wrong guess.
    exact = next((r for r in restaurants if q == r.name.lower()), None)
    if exact:
        ranked = [x for x in rank(_tokens(exact.name)) if x[1].restaurant_id == exact.id]
        results = [result for _, result in ranked]
        note = None if results else f"{exact.name} has nothing that fits this user and filters."
        return SearchResult(city=city_name, count=len(results), restaurants=results, note=note)

    tokens, spelt = _spell(db, _tokens(query))
    ranked = rank(tokens)
    notes = [f"Showing matches for {', '.join(spelt)}."] if spelt else []
    if tokens:
        named = [r for r in in_city if q in r.name.lower()]
        if named and open_only and not any(open_now(r, at) for r in named):
            closed = named[0]
            notes.append(
                f"{closed.name} is closed now and can't take orders: it opens at "
                f"{opens_at(closed)} IST."
                if closed.is_open
                else f"{closed.name} is closed and can't take orders."
            )
        elif not named and any(name_score(r) for r in in_city):
            notes.append(
                f"No restaurant in {city_name} is named exactly {query!r}. These are the "
                "closest real matches; check with the user before ordering."
            )
        elif ranked and len(tokens) > 1 and ranked[0][0] < 0.9:
            notes.append(f"Nothing matches all of {query!r}; these match part of it.")
        if blocked:
            notes.append(
                f"{blocked} restaurant(s) have dishes matching {query!r}, but none that fit the "
                "user's diet, allergens, foods to avoid and filters; they are left out."
            )
        if not ranked:
            ranked = rank([])  # nothing matched the words: show the best safe options
            notes.append(f"Nothing safe matched {query!r}. Showing other safe options instead.")
    elif q:  # nothing searchable in the query ("something"): say these aren't matches
        notes.append(
            f"{query!r} names no dish, cuisine or restaurant: these are top-rated options."
        )
    if not ranked:
        notes.append(f"No open restaurant in {city_name} fits these filters and the profile.")
    results = [result for _, result in ranked[:limit]]
    return SearchResult(
        city=city_name, count=len(results), restaurants=results, note=" ".join(notes) or None
    )


# ---------- menu ----------


def get_menu(db: Session, user: User, restaurant_id: str) -> Menu:
    restaurant = _restaurant(db, restaurant_id)
    travel = _travel(restaurant, user)
    dishes = db.scalars(select(Dish).where(Dish.restaurant_id == restaurant.id)).all()
    items = []
    for d in dishes:
        conflicts = dish_conflicts(d, user)
        items.append(
            MenuDish(
                dish_id=d.id,
                name=d.name,
                price=d.price,
                veg_type=d.veg_type,
                jain_friendly=d.jain_friendly,
                spice_level=d.spice_level,
                allergens=d.allergens,
                prep_minutes=d.prep_minutes,
                eta_minutes=d.prep_minutes + travel,
                rating=d.rating,
                allowed_for_user=not conflicts,
                conflicts=conflicts,
            )
        )
    items.sort(key=lambda m: (not m.allowed_for_user, -m.rating))
    notes = []
    if not restaurant.is_open:
        notes.append("Closed: it can't take orders.")
    elif not open_now(restaurant):
        notes.append(
            f"Closed now (open {restaurant.open_hours} IST): it can't take orders until "
            f"{opens_at(restaurant)}."
        )
    if restaurant.city != user.city:
        notes.append(f"This restaurant is in {restaurant.city}; the user is in {user.city}.")
    return Menu(
        restaurant_id=restaurant.id,
        name=restaurant.name,
        city=restaurant.city,
        cuisine=restaurant.cuisine,
        rating=restaurant.rating,
        is_open=open_now(restaurant),
        open_hours=restaurant.open_hours,
        distance_km=_distance(restaurant, user),
        description=restaurant.description_safe,
        allowed_count=sum(m.allowed_for_user for m in items),
        dishes=items,
        note=" ".join(notes) or None,
    )


# ---------- cart ----------


def _cart(db: Session, user: User, lock: bool = False) -> Cart:
    stmt = select(Cart).where(Cart.user_id == user.id)
    cart = db.scalar(stmt.with_for_update() if lock else stmt)
    if cart is None:
        cart = Cart(user_id=user.id)
        db.add(cart)
        try:
            db.flush()
        except IntegrityError:  # a parallel request created this user's first cart just now
            db.rollback()
            cart = db.scalar(stmt.with_for_update() if lock else stmt)
    return cart


def _lines(db: Session, cart: Cart) -> list[tuple[CartItem, Dish]]:
    rows = db.execute(
        select(CartItem, Dish)
        .join(Dish, Dish.id == CartItem.dish_id)
        .where(CartItem.cart_id == cart.id)
        .order_by(CartItem.dish_id)
    ).all()
    return [(item, dish) for item, dish in rows]


def _line_items(lines: list[tuple[CartItem, Dish]]) -> list[LineItem]:
    return [
        LineItem(
            dish_id=d.id, name=d.name, qty=i.qty, unit_price=d.price, line_total=d.price * i.qty
        )
        for i, d in lines
    ]


def _cart_hash(restaurant_id: str | None, lines: list[tuple[CartItem, Dish]], user: User) -> str:
    """Restaurant, items (sorted by dish id, so adding order never matters) and the delivery
    point: a preview shown for one address can't place an order to another."""
    items = ",".join(sorted(f"{d.id}:{i.qty}" for i, d in lines))
    where = f"{user.address_text}|{user.lat}|{user.lng}"
    return hashlib.sha256(f"{restaurant_id}|{items}|{where}".encode()).hexdigest()


def _warnings(user: User, restaurant: Restaurant | None, dishes: list[Dish], total: int) -> list:
    warnings = []
    if restaurant is None:
        return warnings
    if not open_now(restaurant):
        warnings.append(f"{restaurant.name} is closed now; this cart can't be ordered.")
    for d in dishes:
        if conflicts := dish_conflicts(d, user):
            warnings.append(f"{d.name} no longer fits your profile ({', '.join(conflicts)}).")
    km = _distance(restaurant, user)
    if km > FAR_KM:
        warnings.append(f"{restaurant.name} is in {restaurant.city}, about {km:.0f} km away.")
    if total > settings.high_value_threshold:
        warnings.append(
            f"Total ₹{total} is above ₹{settings.high_value_threshold}: "
            "the user must confirm again (HIGH_VALUE)."
        )
    if user.default_budget is not None and total > user.default_budget:
        warnings.append(
            f"Total ₹{total} is above the user's budget of ₹{user.default_budget} (OVER_BUDGET)."
        )
    return warnings


def _cart_view(db: Session, user: User, cart: Cart) -> CartView:
    lines = _lines(db, cart)
    restaurant = db.get(Restaurant, cart.restaurant_id) if lines and cart.restaurant_id else None
    subtotal = sum(i.qty * d.price for i, d in lines)
    eta = None
    if restaurant is not None:
        eta = max(d.prep_minutes for _, d in lines) + _travel(restaurant, user)
    return CartView(
        restaurant_id=restaurant.id if restaurant else None,
        restaurant_name=restaurant.name if restaurant else None,
        restaurant_open=open_now(restaurant) if restaurant else None,
        items=_line_items(lines),
        item_count=sum(i.qty for i, _ in lines),
        subtotal=subtotal,
        eta_minutes=eta,
        delivery_address=user.address_text,
        warnings=_warnings(user, restaurant, [d for _, d in lines], subtotal),
    )


def _empty_cart(db: Session, cart: Cart) -> int:
    """Returns how many cart lines were removed."""
    removed = db.execute(delete(CartItem).where(CartItem.cart_id == cart.id)).rowcount
    cart.restaurant_id = None
    cart.updated_at = utcnow()
    return removed


def view_cart(db: Session, user: User) -> CartView:
    return _cart_view(db, user, _cart(db, user))


def add_to_cart(
    db: Session, user: User, dish_id: str, qty: int = 1, replace_cart: bool = False
) -> CartView:
    dish = _dish(db, dish_id)
    restaurant = db.get(Restaurant, dish.restaurant_id)
    assert_open(restaurant)
    if dish_conflicts(dish, user):
        assert_dish_safe(dish, user, _safe_alternatives(db, dish, user))

    cart = _cart(db, user)
    lines = _lines(db, cart)
    if lines and cart.restaurant_id != dish.restaurant_id:
        if not replace_cart:
            current = db.get(Restaurant, cart.restaurant_id)
            raise TwiggyError(
                "CART_RESTAURANT_CONFLICT",
                f"The cart already has items from {current.name}, and a cart holds one "
                "restaurant. Ask the user; to start over, call add_to_cart again with "
                "replace_cart=true.",
                {"cart_restaurant_id": current.id, "dish_restaurant_id": restaurant.id},
            )
        _empty_cart(db, cart)

    item = db.get(CartItem, (cart.id, dish.id))
    new_qty = (item.qty if item else 0) + qty
    if new_qty > MAX_QTY:
        raise TwiggyError(
            "QUANTITY_LIMIT",
            f"At most {MAX_QTY} of one dish per order (the cart would have {new_qty}).",
            {"dish_id": dish.id, "max_qty": MAX_QTY},
        )
    if item:
        item.qty = new_qty
    else:
        db.add(CartItem(cart_id=cart.id, dish_id=dish.id, qty=new_qty))
    cart.restaurant_id = dish.restaurant_id
    cart.updated_at = utcnow()
    db.commit()
    return _cart_view(db, user, cart)


def update_cart_item(db: Session, user: User, dish_id: str, qty: int) -> CartView:
    cart = _cart(db, user)
    item = db.get(CartItem, (cart.id, dish_id.strip().upper()))
    if item is None:
        if qty == 0:
            return _cart_view(db, user, cart)  # already gone
        raise TwiggyError(
            "NOT_FOUND",
            f"{dish_id} is not in the cart. Use add_to_cart to add it.",
            {"dish_id": dish_id},
        )
    if qty == 0:
        db.delete(item)
        db.flush()
        if not _lines(db, cart):
            cart.restaurant_id = None
    else:
        if qty > item.qty:  # more of it: check it again (removing or reducing is always fine)
            dish = db.get(Dish, item.dish_id)
            assert_open(db.get(Restaurant, dish.restaurant_id))
            if dish_conflicts(dish, user):
                assert_dish_safe(dish, user, _safe_alternatives(db, dish, user))
        item.qty = qty
    cart.updated_at = utcnow()
    db.commit()
    return _cart_view(db, user, cart)


def replace_cart_item(
    db: Session, user: User, dish_id: str, new_dish_id: str, qty: int | None = None
) -> CartView:
    """Swap one cart dish for another. Everything is checked first and the swap is one
    transaction, so the original stays in the cart if the replacement can't be added."""
    cart = _cart(db, user)
    old = db.get(CartItem, (cart.id, dish_id.strip().upper()))
    if old is None:
        raise TwiggyError(
            "NOT_FOUND",
            f"{dish_id} is not in the cart, so there is nothing to replace.",
            {"dish_id": dish_id},
        )
    new = _dish(db, new_dish_id)
    restaurant = db.get(Restaurant, new.restaurant_id)
    assert_open(restaurant)
    if dish_conflicts(new, user):
        assert_dish_safe(new, user, _safe_alternatives(db, new, user))
    others = [i for i, _ in _lines(db, cart) if i.dish_id not in (old.dish_id, new.id)]
    if new.restaurant_id != cart.restaurant_id and others:
        current = db.get(Restaurant, cart.restaurant_id)
        raise TwiggyError(
            "CART_RESTAURANT_CONFLICT",
            f"{new.name} is from {restaurant.name}, but the cart also has other items from "
            f"{current.name}. Nothing was changed. Pick a replacement from {current.name}, or "
            "ask the user before starting a new cart.",
            {"cart_restaurant_id": current.id, "dish_restaurant_id": restaurant.id},
        )
    new_qty = qty or old.qty
    existing = db.get(CartItem, (cart.id, new.id)) if new.id != old.dish_id else None
    total = new_qty + (existing.qty if existing else 0)
    if total > MAX_QTY:
        raise TwiggyError(
            "QUANTITY_LIMIT",
            f"At most {MAX_QTY} of one dish per order (the cart would have {total}).",
            {"dish_id": new.id, "max_qty": MAX_QTY},
        )
    # All checks passed: swap in one transaction.
    if new.id == old.dish_id:
        old.qty = new_qty
    else:
        db.delete(old)
        if existing:
            existing.qty = total
        else:
            db.add(CartItem(cart_id=cart.id, dish_id=new.id, qty=new_qty))
    cart.restaurant_id = new.restaurant_id
    cart.updated_at = utcnow()
    db.commit()
    return _cart_view(db, user, cart)


def clear_cart(db: Session, user: User) -> CartView:
    cart = _cart(db, user)
    _empty_cart(db, cart)
    db.commit()
    return _cart_view(db, user, cart)


# ---------- orders ----------


def _check_cart_items(db: Session, user: User, lines: list[tuple[CartItem, Dish]]) -> None:
    for _, d in lines:
        if dish_conflicts(d, user):
            assert_dish_safe(d, user, _safe_alternatives(db, d, user))


def preview_order(db: Session, user: User) -> OrderPreview:
    cart = _cart(db, user)
    lines = _lines(db, cart)
    if not lines:
        raise TwiggyError("CART_EMPTY", "The cart is empty. Add dishes with add_to_cart first.")
    restaurant = db.get(Restaurant, cart.restaurant_id)
    assert_open(restaurant)
    _check_cart_items(db, user, lines)

    total = sum(i.qty * d.price for i, d in lines)
    acks = required_acks(total, user)
    confirmation = Confirmation(
        user_id=user.id,
        cart_hash=_cart_hash(restaurant.id, lines, user),
        total=total,
        required_acks=acks,
        expires_at=utcnow() + timedelta(seconds=settings.confirmation_ttl_seconds),
    )
    db.add(confirmation)
    db.commit()

    cid = str(confirmation.id)
    if acks:
        next_step = (
            "Show this preview and get an explicit yes. Then ask again about "
            f"{' and '.join(acks)} (see warnings). Only after both answers are yes, call "
            f"place_order(confirmation_id='{cid}', acks={acks})."
        )
    else:
        next_step = (
            "Show this preview to the user and wait for an explicit yes, then call "
            f"place_order(confirmation_id='{cid}')."
        )
    return OrderPreview(
        confirmation_id=cid,
        expires_at=confirmation.expires_at,
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        items=_line_items(lines),
        total=total,
        eta_minutes=max(d.prep_minutes for _, d in lines) + _travel(restaurant, user),
        delivery_address=user.address_text,
        required_acks=acks,
        warnings=_warnings(user, restaurant, [d for _, d in lines], total),
        next_step=next_step,
    )


def _ack_message(missing: list[str], total: int, user: User) -> str:
    reasons = []
    if ACK_HIGH_VALUE in missing:
        reasons.append(f"the total ₹{total} is above ₹{settings.high_value_threshold}")
    if "OVER_BUDGET" in missing:
        reasons.append(f"the total ₹{total} is above the budget of ₹{user.default_budget}")
    return (
        f"Not placed: {' and '.join(reasons)}. Ask the user to confirm this specifically, then "
        f"call place_order again with the same confirmation_id and acks={missing}."
    )


def place_order(db: Session, user: User, confirmation_id: str, acks: list[str]) -> PlacedOrder:
    """All checks run inside one transaction with the confirmation row locked; the id is marked
    used only in the final step, together with the order insert."""
    invalid = TwiggyError(
        "CONFIRMATION_INVALID",
        "Unknown confirmation_id. Call preview_order, show the preview to the user, and pass "
        "its confirmation_id after they say yes.",
        {"confirmation_id": confirmation_id},
    )
    try:
        cid = uuid.UUID(confirmation_id.strip())
    except ValueError:
        raise invalid from None
    confirmation = db.scalar(
        select(Confirmation)
        .where(Confirmation.id == cid, Confirmation.user_id == user.id)
        .with_for_update()
    )
    if confirmation is None:
        raise invalid
    if confirmation.used_at is not None:
        raise TwiggyError(
            "CONFIRMATION_USED",
            "This confirmation was already used to place an order. Each one works once.",
            {"confirmation_id": confirmation_id},
        )
    now = utcnow()
    if as_utc(confirmation.expires_at) <= now:
        raise TwiggyError(
            "CONFIRMATION_EXPIRED",
            "This confirmation has expired (they last 10 minutes). Call preview_order again "
            "and confirm with the user.",
            {"confirmation_id": confirmation_id},
        )

    # Lock the cart too: two different previews of one cart must not both become orders.
    cart = _cart(db, user, lock=True)
    lines = _lines(db, cart)
    total = sum(i.qty * d.price for i, d in lines)
    cart_changed = TwiggyError(
        "CART_CHANGED",
        "The cart or delivery address changed after the preview. Call preview_order again "
        "and show the user the new preview.",
    )
    if not lines or _cart_hash(cart.restaurant_id, lines, user) != confirmation.cart_hash:
        raise cart_changed
    if total != confirmation.total:
        raise TwiggyError(
            "CART_CHANGED",
            f"Prices changed after the preview (₹{confirmation.total} -> ₹{total}). Call "
            "preview_order again and show the user the new total.",
            {"previewed_total": confirmation.total, "current_total": total},
        )
    restaurant = db.get(Restaurant, cart.restaurant_id)
    assert_open(restaurant)
    _check_cart_items(db, user, lines)

    needed = sorted(set(confirmation.required_acks) | set(required_acks(total, user)))
    given = {a.strip().upper() for a in acks}
    missing = [a for a in needed if a not in given]
    if missing:
        raise TwiggyError(
            "ACK_REQUIRED",
            _ack_message(missing, total, user),
            {
                "missing_acks": missing,
                "required_acks": needed,
                "total": total,
                "budget": user.default_budget,
                "confirmation_id": confirmation_id,
            },
        )

    # Final step. The conditional update is a second guard: only one caller can flip used_at.
    flipped = db.execute(
        update(Confirmation)
        .where(Confirmation.id == cid, Confirmation.used_at.is_(None))
        .values(used_at=now)
    )
    if flipped.rowcount != 1:
        raise TwiggyError("CONFIRMATION_USED", "This confirmation was already used.")
    prep = max(d.prep_minutes for _, d in lines)
    travel = _travel(restaurant, user)
    items = _line_items(lines)
    order = Order(
        user_id=user.id,
        restaurant_id=restaurant.id,
        items=[i.model_dump() for i in items],
        total=total,
        address_snapshot=user.address_text,
        prep_minutes=prep,
        travel_minutes=travel,
        eta_minutes=prep + travel,
        placed_at=now,
    )
    # Second guard (works on SQLite too): the items we checked must still be there to consume.
    if _empty_cart(db, cart) != len(lines):
        db.rollback()
        raise cart_changed
    db.add(order)
    db.commit()
    return PlacedOrder(
        order_id=str(order.id),
        status="PLACED",
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        items=items,
        total=total,
        eta_minutes=order.eta_minutes,
        delivery_address=order.address_snapshot,
        placed_at=now,
    )


def _order(db: Session, user: User, order_id: str) -> Order:
    try:
        oid = uuid.UUID(order_id.strip())
    except ValueError:
        oid = None
    order = db.scalar(select(Order).where(Order.id == oid, Order.user_id == user.id))
    if order is None:  # someone else's order looks exactly like a missing one
        raise TwiggyError("NOT_FOUND", f"No order {order_id!r} for this user.")
    return order


def _latest_order(db: Session, user: User) -> Order:
    order = db.scalar(
        select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(1)
    )
    if order is None:
        raise TwiggyError("NOT_FOUND", "This user has no orders yet.")
    return order


def track_order(db: Session, user: User, order_id: str | None = None) -> OrderTracking:
    order = _order(db, user, order_id) if order_id else _latest_order(db, user)
    return _tracking(db, order)


def list_orders(db: Session, user: User, limit: int = 20) -> list[OrderTracking]:
    """The user's orders, newest first (for the web app's order history)."""
    orders = db.scalars(
        select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(limit)
    )
    return [_tracking(db, order) for order in orders]


def _tracking(db: Session, order: Order) -> OrderTracking:
    restaurant = db.get(Restaurant, order.restaurant_id)
    now = utcnow()
    status = order_status(order, now)
    t = elapsed_minutes(order, now)
    placed = as_utc(order.placed_at)
    steps = milestones(order.prep_minutes, order.travel_minutes)
    timeline = [
        TimelineStep(
            status=name,
            at=placed + timedelta(minutes=start / settings.sim_speed),
            reached=t >= start,
        )
        for name, start in steps
    ]
    if order.cancelled_at is not None:
        cancelled = as_utc(order.cancelled_at)
        timeline = [step for step in timeline if step.at <= cancelled]
        timeline.append(TimelineStep(status="CANCELLED", at=cancelled, reached=True))
        remaining = 0
    else:
        remaining = max(0, math.ceil((steps[-1][1] - t) / settings.sim_speed))
    return OrderTracking(
        order_id=str(order.id),
        status=status,
        restaurant_name=restaurant.name,
        items=[LineItem(**i) for i in order.items],
        total=order.total,
        placed_at=placed,
        eta_minutes=order.eta_minutes,
        eta_remaining_minutes=remaining,
        delivery_address=order.address_snapshot,
        cancellable=status in CANCELLABLE,
        timeline=timeline,
    )


def cancel_order(db: Session, user: User, order_id: str) -> CancelResult:
    order = _order(db, user, order_id)
    status = order_status(order)
    if status not in CANCELLABLE:
        raise TwiggyError(
            "NOT_CANCELLABLE",
            f"The order is {status}. Orders can be cancelled only while PLACED or ACCEPTED "
            "(before the kitchen starts preparing).",
            {"order_id": order_id, "status": status},
        )
    order.cancelled_at = utcnow()
    db.commit()
    return CancelResult(order_id=str(order.id), status="CANCELLED", message="Order cancelled.")
