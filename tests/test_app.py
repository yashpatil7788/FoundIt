from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
import re
from threading import Barrier
from urllib.parse import urlsplit

from PIL import Image

from Main import app
from extensions import mail
from models import (Feedback, ItemImage, LostFoundItem, MarketplaceItem,
                    SessionLocal, Transaction, User, upload_image_to_supabase,
                    ImageValidationError)
from services import safe_next


def token(client, path="/auth/login"):
    response = client.get(path)
    assert response.status_code == 200, (path, response.status_code)
    match = re.search(rb'name="csrf_token" value="([^"]+)"', response.data)
    if not match:
        match = re.search(rb'name="csrf-token" content="([^"]+)"', response.data)
    assert match, path
    return match.group(1).decode()


def post(client, path, data=None, form="/auth/login"):
    return client.post(path, data={**(data or {}), "csrf_token": token(client, form)})


def login(client, name="buyer", path="/auth/login"):
    return post(client, path, {"username": name, "password": "test-password"}, form=path)


def ids():
    with SessionLocal() as db:
        return {user.username: user.id for user in db.query(User).all()}


def listings():
    with SessionLocal.begin() as db:
        seller = db.query(User).filter_by(username="seller").one()
        item = MarketplaceItem(name="Book", description="A textbook", category="Books",
                               condition="good", price=100, location="Campus",
                               contact_info="1234567890", user_id=seller.id, status="available")
        lost = LostFoundItem(name="Notebook", description="Blue cover", category="Books",
                             status="found", date=datetime(2026, 1, 1, 12), location="Library",
                             contact_info="1234567890", priority=2, user_id=seller.id)
        db.add_all([item, lost])
        db.flush()
        db.add_all([ItemImage(item_type="marketplace", item_id=item.id, image_url="https://example.invalid/book.jpg"),
                    ItemImage(item_type="lost_found", item_id=lost.id, image_url="https://example.invalid/notebook.jpg")])
        return item.id, lost.id


def test_csrf_and_login_redirect(client):
    assert client.post("/auth/login", data={"username": "buyer", "password": "test-password"}).status_code == 400
    response = login(client, path="/auth/login?next=https://evil.invalid")
    assert response.status_code == 302
    assert response.headers["Location"] == "/lost/"
    assert client.get("/auth/logout").status_code == 405
    assert safe_next("//evil.invalid") is None
    assert safe_next("/\\evil.invalid") is None
    assert safe_next("/market/") == "/market/"


def test_guest_read_only(client):
    market, lost = listings()
    assert post(client, "/auth/continue_without_login").status_code == 302
    assert client.get("/lost/").status_code == 200
    detail = client.get(f"/lost/item/{lost}")
    assert b"1234567890" not in detail.data
    assert post(client, f"/market/buy/{market}", form="/market/").status_code == 302
    assert client.get("/auth/profile").status_code == 302
    with SessionLocal() as db:
        assert db.get(MarketplaceItem, market).status == "available"


def test_registration_resend_and_role(client):
    with mail.record_messages() as messages:
        result = post(client, "/auth/register", {
            "username": "newfaculty", "email": "new@example.invalid",
            "password": "new-password", "confirm_password": "new-password", "role": "faculty"
        }, form="/auth/register")
        assert result.status_code == 302
        assert len(messages) == 1
        result = post(client, "/auth/resend_confirmation", {"email": "new@example.invalid"})
        assert result.status_code == 302
        assert len(messages) == 2
        link = urlsplit(messages[-1].body.split()[-1]).path
        assert client.get(link).status_code == 302
    with SessionLocal() as db:
        user = db.query(User).filter_by(username="newfaculty").one()
        assert user.role == "faculty"
        assert user.is_confirmed
        assert not user.is_admin


def test_profile_email_and_role(client):
    login(client)
    with mail.record_messages() as messages:
        result = post(client, "/auth/update_profile", {
            "username": "buyer", "email": "changed@example.invalid",
            "current_password": "test-password", "role": "admin"
        }, form="/auth/profile")
        assert result.status_code == 302
        with SessionLocal() as db:
            user = db.query(User).filter_by(username="buyer").one()
            assert user.email == "buyer@example.invalid"
            assert user.role == "student" and not user.is_admin
        assert len(messages) == 1
        link = urlsplit(messages[0].body.split()[-1]).path
        assert client.get(link).status_code == 302
    with SessionLocal() as db:
        assert db.query(User).filter_by(username="buyer").one().email == "changed@example.invalid"


def test_purchase_atomic_and_no_get(client):
    item_id, _ = listings()
    login(client)
    assert client.get(f"/market/buy/{item_id}").status_code == 405
    response = post(client, f"/market/buy/{item_id}", form=f"/market/item/{item_id}")
    assert response.status_code == 200
    assert response.headers["Content-Disposition"].startswith("attachment;")
    assert post(client, f"/market/buy/{item_id}", form="/market/").status_code == 302
    with SessionLocal() as db:
        assert db.get(MarketplaceItem, item_id).status == "sold"
        assert db.query(Transaction).filter_by(item_id=item_id).count() == 1


def test_concurrent_buyers():
    item_id, _ = listings()
    clients = [app.test_client(), app.test_client()]
    for client, name in zip(clients, ["buyer", "other"]):
        login(client, name)
    tokens = [token(client, "/market/") for client in clients]
    barrier = Barrier(2)
    def purchase(index):
        barrier.wait(timeout=5)
        return clients[index].post(f"/market/buy/{item_id}", data={"csrf_token": tokens[index]}).status_code
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(purchase, range(2))) == [200, 302]
    with SessionLocal() as db:
        assert db.query(Transaction).filter_by(item_id=item_id).count() == 1


def test_claim_and_feedback(client):
    market, lost = listings()
    login(client)
    assert post(client, f"/lost/item/{lost}/claim", form=f"/lost/item/{lost}").status_code == 302
    assert post(client, f"/lost/item/{lost}/claim", form="/lost/").status_code == 302
    assert post(client, f"/market/item/{market}/feedback", {"rating": "4", "comment": "Helpful"}, form=f"/market/item/{market}").status_code == 302
    assert b"Helpful" in client.get(f"/market/item/{market}").data
    with SessionLocal() as db:
        assert db.get(LostFoundItem, lost).status == "claimed"
        assert db.query(Feedback).filter_by(item_id=market, item_type="marketplace").count() == 1


def test_owner_edit_images_and_date(client):
    market, lost = listings()
    login(client, "seller")
    assert b"book.jpg" in client.get(f"/market/edit/{market}").data
    assert b"notebook.jpg" in client.get(f"/lost/edit/{lost}").data
    assert b"book.jpg" in client.get("/auth/profile").data
    result = post(client, f"/lost/edit/{lost}", {
        "name": "Notebook", "description": "Blue cover", "category": "Books",
        "priority": "2", "status": "found", "date": "2026-03-04T14:30", "location": "Library",
        "contact_info": "1234567890",
    }, form=f"/lost/edit/{lost}")
    assert result.status_code == 302
    with SessionLocal() as db:
        assert db.get(LostFoundItem, lost).date == datetime(2026, 3, 4, 14, 30)


def test_image_validation(client, monkeypatch):
    from werkzeug.datastructures import FileStorage
    import models
    uploads = []
    class Storage:
        def from_(self, bucket):
            return self
        def upload(self, path, file, file_options):
            uploads.append((path, file, file_options))
    monkeypatch.setattr(models, "supabase", type("Client", (), {"storage": Storage()})())
    try:
        upload_image_to_supabase(FileStorage(stream=BytesIO(b"not an image")), "malicious.jpg", "images")
        assert False, "invalid image accepted"
    except ImageValidationError:
        pass
    stream = BytesIO()
    Image.new("RGB", (1500, 800), "blue").save(stream, "PNG")
    stream.seek(0)
    url = upload_image_to_supabase(FileStorage(stream=stream), "valid.png", "images")
    assert url.endswith(".jpg")
    assert Image.open(BytesIO(uploads[0][1])).width == 1280


def test_rate_limit(client):
    initial = token(client)
    for _ in range(10):
        assert client.post("/auth/login", data={"username": "buyer", "password": "wrong", "csrf_token": initial}).status_code == 200
    result = client.post("/auth/login", data={"username": "buyer", "password": "test-password", "csrf_token": initial})
    assert result.status_code == 302
    with client.session_transaction() as session:
        assert "_user_id" not in session


def test_email_failure_can_be_recovered(client, monkeypatch):
    original_send = mail.send
    def unavailable(message):
        raise RuntimeError("test SMTP failure")
    monkeypatch.setattr(mail, "send", unavailable)
    result = post(client, "/auth/register", {
        "username": "recoverable", "email": "recover@example.invalid",
        "password": "new-password", "confirm_password": "new-password", "role": "student",
    }, form="/auth/register")
    assert result.status_code == 302
    with SessionLocal() as db:
        assert not db.query(User).filter_by(username="recoverable").one().is_confirmed
    monkeypatch.setattr(mail, "send", original_send)
    with mail.record_messages() as messages:
        post(client, "/auth/resend_confirmation", {"email": "recover@example.invalid"})
        assert len(messages) == 1


def test_unauthorized_owner_edit_delete(client):
    market, lost = listings()
    login(client)
    assert client.get(f"/market/edit/{market}").status_code == 302
    assert client.get(f"/lost/edit/{lost}").status_code == 302
    assert post(client, f"/market/delete/{market}", form=f"/market/item/{market}").status_code == 302
    assert post(client, f"/lost/delete/{lost}", form=f"/lost/item/{lost}").status_code == 302
    with SessionLocal() as db:
        assert not db.get(MarketplaceItem, market).is_deleted
        assert not db.get(LostFoundItem, lost).is_deleted


def test_create_listing_validates_input_and_file(client, monkeypatch):
    import models
    login(client, "seller")
    uploads = []
    class Storage:
        def from_(self, bucket):
            return self
        def upload(self, path, file, file_options):
            uploads.append(path)
        def remove(self, paths):
            pass
    monkeypatch.setattr(models, "supabase", type("Client", (), {"storage": Storage()})())
    fields = {"name": "Textbook", "description": "Good condition", "category": "Books",
              "condition": "good", "price": "-20", "location": "Library", "contact_info": "1234567890"}
    # Invalid price is rejected before an upload occurs.
    assert post(client, "/market/new", {**fields, "image": (BytesIO(b"fake"), "image.jpg")}, form="/market/new").status_code == 200
    assert not uploads
    fields["price"] = "90.50"
    assert post(client, "/market/new", {**fields, "image": (BytesIO(b"fake"), "image.jpg")}, form="/market/new").status_code == 200
    assert not uploads
    image = BytesIO()
    Image.new("RGB", (20, 20), "green").save(image, "PNG")
    image.seek(0)
    assert post(client, "/market/new", {**fields, "image": (image, "image.png")}, form="/market/new").status_code == 302
    with SessionLocal() as db:
        item = db.query(MarketplaceItem).filter_by(name="Textbook").one()
        assert str(item.price).startswith("90.50")
        assert db.query(ItemImage).filter_by(item_type="marketplace", item_id=item.id).count() == 1
    assert len(uploads) == 1
