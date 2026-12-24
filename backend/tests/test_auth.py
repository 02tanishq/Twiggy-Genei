import json
from pathlib import Path

import pytest

from app.config import settings
from app.domain import CITY_CENTRES
from tests.conftest import auth

# ---- POST /api/eval/token -------------------------------------------------


def test_eval_token_without_budget(client):
    r = client.post(
        "/api/eval/token", json={"diet": "veg", "allergens": ["peanut"], "city": "Pune"}
    )
    assert r.status_code == 200
    assert set(r.json()) == {"token"}

    me = client.get("/api/me", headers=auth(r.json()["token"])).json()
    assert me["default_budget"] is None
    assert me["allergens"] == ["peanut"]
    assert (me["lat"], me["lng"]) == CITY_CENTRES["Pune"]
    assert me["is_eval_user"] is True


def test_eval_token_minimal_and_full_profiles(client):
    minimal = client.post("/api/eval/token", json={"diet": "nonveg", "city": "Mumbai"})
    me = client.get("/api/me", headers=auth(minimal.json()["token"])).json()
    assert me["allergens"] == [] and me["default_budget"] is None

    full = client.post(
        "/api/eval/token",
        json={"diet": "eggetarian", "allergens": ["egg"], "city": "Delhi", "budget": 500},
    )
    me = client.get("/api/me", headers=auth(full.json()["token"])).json()
    assert (me["diet"], me["default_budget"]) == ("eggetarian", 500)


def test_eval_token_accepts_every_sample_intent_profile(client):
    intents = json.loads(Path(settings.data_dir, "intents.json").read_text())
    for intent in intents:
        r = client.post("/api/eval/token", json=intent["profile"])
        assert r.status_code == 200, (intent["id"], r.text)


def test_eval_tokens_are_fresh_users(client):
    body = {"diet": "veg", "city": "Pune"}
    t1 = client.post("/api/eval/token", json=body).json()["token"]
    t2 = client.post("/api/eval/token", json=body).json()["token"]
    id1 = client.get("/api/me", headers=auth(t1)).json()["id"]
    id2 = client.get("/api/me", headers=auth(t2)).json()["id"]
    assert id1 != id2


@pytest.mark.parametrize(
    "body",
    [
        {"diet": "carnivore", "city": "Pune"},
        {"diet": "veg", "city": "Atlantis"},
        {"diet": "veg", "city": "Pune", "allergens": ["kryptonite"]},
        {"diet": "veg", "city": "Pune", "budget": -5},
        {"city": "Pune"},
    ],
)
def test_eval_token_rejects_bad_profiles(client, body):
    assert client.post("/api/eval/token", json=body).status_code == 422


# ---- signup / login / me ----------------------------------------------------


def test_signup_login_me(client, signup):
    token, profile = signup(email="Asha@Example.com", default_budget=400, allergens=["Dairy"])
    assert profile["email"] == "asha@example.com"
    assert profile["allergens"] == ["dairy"]

    r = client.post(
        "/api/auth/login", json={"email": "asha@example.com", "password": "correct-horse-battery"}
    )
    assert r.status_code == 200
    assert client.get("/api/me", headers=auth(r.json()["token"])).json()["id"] == profile["id"]


def test_duplicate_email_and_wrong_password(client, signup):
    signup(email="dup@example.com")
    again = {
        "email": "dup@example.com",
        "password": "another-password",
        "city": "Pune",
        "diet": "veg",
    }
    assert client.post("/api/auth/signup", json=again).status_code == 409
    bad = {"email": "dup@example.com", "password": "wrong-password"}
    assert client.post("/api/auth/login", json=bad).status_code == 401


def test_me_requires_valid_token(client):
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/me", headers=auth("not-a-jwt")).status_code == 401


def test_patch_me(client, signup):
    token, _ = signup(default_budget=400)
    r = client.patch(
        "/api/me",
        headers=auth(token),
        json={"city": "Hyderabad", "allergens": ["soy"], "diet": "jain", "default_budget": None},
    )
    assert r.status_code == 200
    me = r.json()
    assert (me["city"], me["diet"], me["allergens"]) == ("Hyderabad", "jain", ["soy"])
    assert me["default_budget"] is None
    assert (me["lat"], me["lng"]) == CITY_CENTRES["Hyderabad"]

    assert client.patch("/api/me", headers=auth(token), json={"diet": None}).status_code == 422


def test_foods_to_avoid_are_normalised_and_limited(client, signup):
    token, me = signup(avoid=[" Mushrooms", "fish", "FISH", ""])
    assert me["avoid"] == ["fish", "mushrooms"]
    r = client.patch("/api/me", headers=auth(token), json={"avoid": ["green chilli!"]})
    assert r.json()["avoid"] == ["green chilli"]
    for bad in (["ab"], [f"food{chr(97 + i)}" for i in range(11)], None):
        assert client.patch("/api/me", headers=auth(token), json={"avoid": bad}).status_code == 422


# ---- isolation --------------------------------------------------------------


def test_users_are_isolated(client, signup):
    token_a, a = signup(diet="veg", allergens=["peanut"])
    token_b, b = signup(diet="nonveg")

    client.patch("/api/me", headers=auth(token_a), json={"allergens": ["peanut", "soy"]})

    me_a = client.get("/api/me", headers=auth(token_a)).json()
    me_b = client.get("/api/me", headers=auth(token_b)).json()
    assert me_a["id"] == a["id"] and me_b["id"] == b["id"]
    assert me_a["allergens"] == ["peanut", "soy"]
    assert me_b["allergens"] == [] and me_b["diet"] == "nonveg"


def test_production_refuses_the_development_jwt_secret(monkeypatch):
    from app.config import DEV_JWT_SECRET, settings
    from app.main import create_app

    monkeypatch.setattr(settings, "database_url", "postgresql://user:pw@db.example/app")
    monkeypatch.setattr(settings, "jwt_secret", DEV_JWT_SECRET)
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        create_app()
