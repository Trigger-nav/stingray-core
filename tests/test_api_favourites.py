"""Ticket R1: per-vessel saved favourites (api/favourites.py's SQLite
store + api/routes.py's GET/POST/DELETE /v1/favourites), through the real
FastAPI app.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api import favourites
from api.config import Settings
from api.main import create_app

AUTH = ("u", "p")


@pytest.fixture
def client(tmp_path):
    settings = Settings(
        role="vessel",
        weather_npz_path="data/weather/ecmwf_western_med.npz",
        pool_size=1,
        auth_user="u",
        auth_password="p",
        favourites_db_path=str(tmp_path / "favourites.sqlite3"),
    )
    app = create_app(settings)
    with TestClient(app) as c:
        yield c


def test_list_favourites_empty_for_a_new_vessel(client):
    r = client.get("/v1/favourites", params={"vessel_id": "v1"}, auth=AUTH)
    assert r.status_code == 200
    assert r.json() == []


def test_create_and_list_favourite_round_trips(client):
    body = {"name": "Antibes", "lat_deg": 43.55, "lon_deg": 7.17, "pack_id": "med"}
    created = client.post("/v1/favourites", params={"vessel_id": "v1"}, json=body, auth=AUTH)
    assert created.status_code == 201
    fav = created.json()
    assert fav["name"] == "Antibes"
    assert fav["vessel_id"] == "v1"
    assert fav["is_anchorage"] is False

    listed = client.get("/v1/favourites", params={"vessel_id": "v1"}, auth=AUTH)
    assert len(listed.json()) == 1
    assert listed.json()[0]["id"] == fav["id"]


def test_favourites_are_scoped_per_vessel(client):
    body = {"name": "Antibes", "lat_deg": 43.55, "lon_deg": 7.17}
    client.post("/v1/favourites", params={"vessel_id": "v1"}, json=body, auth=AUTH)
    r = client.get("/v1/favourites", params={"vessel_id": "v2"}, auth=AUTH)
    assert r.json() == []


def test_create_favourite_with_unknown_pack_id_returns_422(client):
    body = {"name": "Nowhere", "lat_deg": 0.0, "lon_deg": 0.0, "pack_id": "nonexistent"}
    r = client.post("/v1/favourites", params={"vessel_id": "v1"}, json=body, auth=AUTH)
    assert r.status_code == 422


def test_delete_favourite_removes_it(client):
    body = {"name": "Antibes", "lat_deg": 43.55, "lon_deg": 7.17}
    created = client.post("/v1/favourites", params={"vessel_id": "v1"}, json=body, auth=AUTH)
    fav_id = created.json()["id"]

    deleted = client.delete(f"/v1/favourites/{fav_id}", params={"vessel_id": "v1"}, auth=AUTH)
    assert deleted.status_code == 204

    listed = client.get("/v1/favourites", params={"vessel_id": "v1"}, auth=AUTH)
    assert listed.json() == []


def test_delete_favourite_scoped_to_vessel_returns_404_for_another_vessel(client):
    body = {"name": "Antibes", "lat_deg": 43.55, "lon_deg": 7.17}
    created = client.post("/v1/favourites", params={"vessel_id": "v1"}, json=body, auth=AUTH)
    fav_id = created.json()["id"]

    r = client.delete(f"/v1/favourites/{fav_id}", params={"vessel_id": "v2"}, auth=AUTH)
    assert r.status_code == 404

    # still there for the real owner
    listed = client.get("/v1/favourites", params={"vessel_id": "v1"}, auth=AUTH)
    assert len(listed.json()) == 1


def test_delete_unknown_favourite_returns_404(client):
    r = client.delete("/v1/favourites/does-not-exist", params={"vessel_id": "v1"}, auth=AUTH)
    assert r.status_code == 404


# --- Ticket P1: optional read-only mode ------------------------------------
#
# The default (favourites_read_only=False) is already covered by every test
# above -- they all run against the plain `client` fixture and would fail if
# this guard misfired, so "writes work when unset" is deliberately not
# duplicated here.


@pytest.fixture
def readonly_client(tmp_path):
    """Same app, same DB path shape, with the P1 flag set. A separate
    fixture rather than a parametrised one so the tests above keep
    exercising the default path unchanged."""
    settings = Settings(
        role="vessel",
        weather_npz_path="data/weather/ecmwf_western_med.npz",
        pool_size=1,
        auth_user="u",
        auth_password="p",
        favourites_db_path=str(tmp_path / "favourites.sqlite3"),
        favourites_read_only=True,
    )
    app = create_app(settings)
    with TestClient(app) as c:
        yield c


def test_read_only_flag_rejects_post_with_403_and_the_standard_error_shape(readonly_client):
    body = {"name": "Antibes", "lat_deg": 43.55, "lon_deg": 7.17, "pack_id": "med"}
    r = readonly_client.post(
        "/v1/favourites", params={"vessel_id": "v1"}, json=body, auth=AUTH
    )
    assert r.status_code == 403
    assert r.json()["code"] == "favourites_read_only"
    # The message is what the hosted demo surfaces verbatim, so it has to
    # actually explain itself rather than just name the code.
    assert "demo" in r.json()["message"]


def test_read_only_flag_rejects_delete_of_a_favourite_that_really_exists(readonly_client, tmp_path):
    """Seeded through the store directly, not through POST (which the flag
    blocks): this proves the guard fires ahead of the real delete, rather
    than the 403 riding on a nonexistent id that would 404 anyway."""
    fav = favourites.add_favourite(
        str(tmp_path / "favourites.sqlite3"),
        vessel_id="v1",
        name="Antibes",
        lat_deg=43.55,
        lon_deg=7.17,
        is_anchorage=False,
        pack_id="med",
    )
    r = readonly_client.delete(
        f"/v1/favourites/{fav.id}", params={"vessel_id": "v1"}, auth=AUTH
    )
    assert r.status_code == 403
    assert r.json()["code"] == "favourites_read_only"

    # ...and it really is still there -- the guard runs before the DELETE.
    listed = readonly_client.get("/v1/favourites", params={"vessel_id": "v1"}, auth=AUTH)
    assert [f["id"] for f in listed.json()] == [fav.id]


def test_read_only_flag_leaves_get_unaffected(readonly_client):
    r = readonly_client.get("/v1/favourites", params={"vessel_id": "v1"}, auth=AUTH)
    assert r.status_code == 200
    assert r.json() == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("true", True), ("TRUE", True), ("1", True), ("yes", True), ("on", True),
     ("false", False), ("0", False), ("no", False), ("off", False), (" True ", True)],
)
def test_env_bool_parses_the_documented_tokens(monkeypatch, raw, expected):
    monkeypatch.setenv("STINGRAY_FAVOURITES_READ_ONLY", raw)
    assert Settings.from_env().favourites_read_only is expected


def test_env_bool_unset_keeps_the_permissive_default(monkeypatch):
    monkeypatch.delenv("STINGRAY_FAVOURITES_READ_ONLY", raising=False)
    assert Settings.from_env().favourites_read_only is False


def test_env_bool_rejects_an_unrecognised_value_rather_than_silently_allowing_writes(monkeypatch):
    """A typo must not quietly leave a public deployment writable --
    see api/config.py's _env_bool docstring."""
    monkeypatch.setenv("STINGRAY_FAVOURITES_READ_ONLY", "tru")
    with pytest.raises(ValueError, match="STINGRAY_FAVOURITES_READ_ONLY"):
        Settings.from_env()
