import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from database import Base, get_db
from main import create_app
from models import User


class AuthenticatedTravelApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.secret_patch = patch.dict(
            os.environ,
            {"JWT_SECRET_KEY": "test-only-signing-key-with-at-least-32-bytes"},
        )
        self.secret_patch.start()
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.graph = object()
        self.app = create_app(graph_override=self.graph)

        def override_db():
            with Session(self.engine) as session:
                yield session

        self.app.dependency_overrides[get_db] = override_db
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self.app.dependency_overrides.clear()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()
        self.secret_patch.stop()

    @staticmethod
    def _registration_payload(email: str = "avery@example.com") -> dict:
        return {
            "given_name": "Avery",
            "family_name": "Example",
            "email": email,
            "phone": "+14155550123",
            "city": "San Francisco",
            "state_province": "California",
            "country": "us",
            "password": "correct horse battery",
        }

    def _create_authenticated_user(self) -> str:
        registration = self.client.post(
            "/auth/register",
            json=self._registration_payload(),
        )
        self.assertEqual(registration.status_code, 201)
        login = self.client.post(
            "/auth/login",
            json={
                "email": "avery@example.com",
                "password": "correct horse battery",
            },
        )
        self.assertEqual(login.status_code, 200)
        return login.json()["access_token"]

    def test_registration_login_and_current_user(self) -> None:
        response = self.client.post(
            "/auth/register",
            json=self._registration_payload(),
        )
        self.assertEqual(response.status_code, 201)
        self.assertNotIn("password_hash", response.json())
        self.assertEqual(response.json()["country"], "US")

        with Session(self.engine) as session:
            user = session.scalar(select(User).where(User.email == "avery@example.com"))
            self.assertIsNotNone(user)
            self.assertNotEqual(user.password_hash, "correct horse battery")

        duplicate = self.client.post(
            "/auth/register",
            json=self._registration_payload(),
        )
        self.assertEqual(duplicate.status_code, 409)

        invalid_login = self.client.post(
            "/auth/login",
            json={"email": "avery@example.com", "password": "wrong password"},
        )
        self.assertEqual(invalid_login.status_code, 401)

        login = self.client.post(
            "/auth/login",
            json={
                "email": "avery@example.com",
                "password": "correct horse battery",
            },
        )
        token = login.json()["access_token"]
        profile = self.client.get(
            "/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(profile.status_code, 200)
        self.assertEqual(profile.json()["given_name"], "Avery")

    def test_travel_endpoint_requires_auth_and_passes_profile(self) -> None:
        with patch("main.run_travel_agent") as run:
            unauthorized = self.client.post(
                "/travel/chat",
                json={"message": "Fly to New York"},
            )
            self.assertEqual(unauthorized.status_code, 401)
            run.assert_not_called()

            token = self._create_authenticated_user()
            conversation_id = uuid4()
            run.return_value = {
                "messages": [AIMessage(content="Choose a flight.")],
                "flight_results": [{
                    "offer_id": "offer-1",
                    "passengers": [{"id": "internal-passenger-id"}],
                }],
                "__interrupt__": (SimpleNamespace(
                    value={
                        "type": "flight_offer_selection",
                        "question": "Choose an offer.",
                    }
                ),),
            }
            response = self.client.post(
                "/travel/chat",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "conversation_id": str(conversation_id),
                    "message": "Fly to New York",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "needs_input")
        self.assertEqual(response.json()["conversation_id"], str(conversation_id))
        self.assertNotIn("passengers", response.json()["flight_options"][0])
        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs["user_profile"]["given_name"], "Avery")
        self.assertEqual(kwargs["user_profile"]["city"], "San Francisco")
        self.assertTrue(kwargs["thread_id"].startswith(f"user:{kwargs['user_id']}:"))
        self.assertIs(kwargs["graph"], self.graph)


if __name__ == "__main__":
    unittest.main()
