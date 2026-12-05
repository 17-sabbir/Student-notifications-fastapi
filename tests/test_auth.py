import os
import unittest
from unittest.mock import AsyncMock, patch
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

# Ensure test environment has required settings before importing app
os.environ.setdefault("CORS_ORIGINS", "http://localhost:3000")
os.environ.setdefault("DB_URL", "sqlite+aiosqlite:///:memory:")

from app.db.session import Base, get_db  # noqa: E402
from app.models.user import User  # noqa: E402
from app.core.security import get_password_hash  # noqa: E402
from main import app, application  # noqa: E402

TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"


class BackendApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(
            TEST_DATABASE_URL,
            echo=False,
            future=True,
            poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
        self.session_factory = async_sessionmaker(
            self.engine, class_=AsyncSession, expire_on_commit=False
        )
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)

        async def override_get_db():
            async with self.session_factory() as session:
                try:
                    yield session
                finally:
                    await session.close()

        app.dependency_overrides[get_db] = override_get_db
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self):
        await self.client.aclose()
        app.dependency_overrides.clear()
        await self.engine.dispose()
        if os.path.exists("test_suite.db"):
            os.remove("test_suite.db")

    async def test_health(self):
        response = await self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "healthy")

    def test_wsgi_application_health(self):
        import io

        captured = {}

        def start_response(status, headers):
            captured["status"] = status
            captured["headers"] = headers

        environ = {
            "REQUEST_METHOD": "GET",
            "SCRIPT_NAME": "",
            "PATH_INFO": "/health",
            "QUERY_STRING": "",
            "SERVER_NAME": "notify.uerd.org",
            "SERVER_PORT": "443",
            "wsgi.url_scheme": "https",
            "wsgi.input": io.BytesIO(b""),
        }
        chunks = application(environ, start_response)
        self.assertEqual(captured["status"], "200 OK")
        self.assertIn(b'"healthy"', b"".join(chunks))

    async def test_firebase_auth_unverified_student_rejected(self):
        with patch(
            "app.services.firebase_auth.FirebaseAuthService.verify_id_token",
            new=AsyncMock(return_value={"uid": "u1", "email": "student@example.com", "email_verified": False}),
        ):
            response = await self.client.post(
                "/auth/firebase",
                headers={"Authorization": "Bearer fake-token"},
            )
            self.assertEqual(response.status_code, 403)

    async def test_verified_admin_keeps_verification_on_firebase_login(self):
        async with self.session_factory() as db:
            admin = User(
                id="admin-1",
                email="newadmin@example.com",
                hashed_password=get_password_hash("Pass123!"),
                role="admin",
                is_verified=True,
                is_active=True,
            )
            db.add(admin)
            await db.commit()

        # Simulate Firebase still having email_verified=False on the admin token
        with patch(
            "app.services.firebase_auth.FirebaseAuthService.verify_id_token",
            new=AsyncMock(return_value={"uid": "a1", "email": "newadmin@example.com", "email_verified": False}),
        ):
            response = await self.client.post(
                "/auth/firebase",
                headers={"Authorization": "Bearer fake-token"},
            )
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertTrue(data["is_verified"])
            self.assertEqual(data["role"], "admin")

    async def test_notification_create_list_read_all_and_delete(self):
        async with self.session_factory() as db:
            admin = User(
                id="admin-1",
                email="admin@example.com",
                hashed_password=get_password_hash("Pass123!"),
                role="admin",
                is_verified=True,
                is_active=True,
            )
            student = User(
                id="student-1",
                email="student@example.com",
                hashed_password=get_password_hash("Pass123!"),
                role="user",
                is_verified=True,
                is_active=True,
            )
            db.add_all([admin, student])
            await db.commit()

        admin_token = {"uid": "a1", "email": "admin@example.com", "email_verified": True}
        student_token = {"uid": "s1", "email": "student@example.com", "email_verified": True}

        with (
            patch(
                "app.services.notification.NotificationService.send_initial_notification_by_id",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "app.services.firebase_auth.FirebaseAuthService.verify_id_token",
                new=AsyncMock(return_value=admin_token),
            ),
        ):
            res = await self.client.post(
                "/admin/notifications",
                json={"title": "Exam Schedule", "body": "Midterms start Monday."},
                headers={"Authorization": "Bearer admin-token"},
            )
            self.assertEqual(res.status_code, 201)
            notif_id = res.json()["id"]

            res2 = await self.client.post(
                "/admin/notifications",
                json={"title": "Library Notice", "body": "Extended hours this week."},
                headers={"Authorization": "Bearer admin-token"},
            )
            self.assertEqual(res2.status_code, 201)

        with patch(
            "app.services.firebase_auth.FirebaseAuthService.verify_id_token",
            new=AsyncMock(return_value=student_token),
        ):
            list_res = await self.client.get(
                "/notifications/",
                headers={"Authorization": "Bearer student-token"},
            )
            self.assertEqual(list_res.status_code, 200)
            items = list_res.json()
            self.assertEqual(len(items), 2)
            self.assertTrue(all(not item["is_read"] for item in items))

            read_all_res = await self.client.patch(
                "/notifications/read-all",
                headers={"Authorization": "Bearer student-token"},
            )
            self.assertEqual(read_all_res.status_code, 200)
            self.assertEqual(read_all_res.json()["updated_count"], 2)

            list_after = await self.client.get(
                "/notifications/",
                headers={"Authorization": "Bearer student-token"},
            )
            self.assertTrue(all(item["is_read"] for item in list_after.json()))

        with patch(
            "app.services.firebase_auth.FirebaseAuthService.verify_id_token",
            new=AsyncMock(return_value=admin_token),
        ):
            del_res = await self.client.delete(
                f"/admin/notifications/{notif_id}",
                headers={"Authorization": "Bearer admin-token"},
            )
            self.assertEqual(del_res.status_code, 200)


if __name__ == "__main__":
    unittest.main()
