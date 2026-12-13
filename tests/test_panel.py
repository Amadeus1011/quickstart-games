import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from panel import app as panel


class PanelSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        panel.GAMES_DIR = Path(self.tempdir.name)
        panel.OPERATIONS.clear()
        game_dir = panel.GAMES_DIR / "project-zomboid"
        game_dir.mkdir()
        metadata = json.loads(
            Path(__file__).parents[1]
            .joinpath("games", "project-zomboid", "meta.json")
            .read_text(encoding="utf-8")
        )
        (game_dir / "meta.json").write_text(json.dumps(metadata), encoding="utf-8")
        (game_dir / ".env").write_text(
            'SERVER_NAME=QuickStart_PZ\n'
            'SERVER_PASSWORD=\n'
            'ADMIN_USERNAME=admin\n'
            'ADMIN_PASSWORD=\n'
            'MAX_PLAYERS=8\n'
            'MAP_NAMES="Muldraugh, KY"\n'
            'MAX_RAM=1024m\n'
            'AUTOSAVE_INTERVAL=15\n'
            'PAUSE_ON_EMPTY=true\n'
            'PUBLIC_SERVER=true\n'
            'DEFAULT_PORT=16261\n'
            'UDP_PORT=16262\n'
            'MOD_NAMES=\n'
            'MOD_WORKSHOP_IDS=\n',
            encoding="utf-8",
        )
        self.client = panel.app.test_client()
        with self.client.session_transaction() as session:
            session["ok"] = True

    def test_settings_validate_and_persist_without_echoing_secrets(self):
        response = self.client.get("/api/games/project-zomboid/settings")
        self.assertEqual(response.status_code, 200)
        password_field = next(
            field for field in response.json["settings"] if field["key"] == "ADMIN_PASSWORD"
        )
        self.assertEqual(password_field["value"], "")
        self.assertFalse(password_field["configured"])

        invalid = self.client.post(
            "/api/games/project-zomboid/settings", json={"values": {"MAX_PLAYERS": "99"}}
        )
        self.assertEqual(invalid.status_code, 400)

        values = {
            "SERVER_NAME": "QuickStartPZ",
            "SERVER_PASSWORD": "Join123",
            "ADMIN_USERNAME": "admin",
            "ADMIN_PASSWORD": "AdminPassword123",
            "MAX_PLAYERS": "8",
            "MAP_NAMES": "Muldraugh, KY;West Point",
            "MOD_NAMES": "",
            "MOD_WORKSHOP_IDS": "",
            "MAX_RAM": "1024m",
            "AUTOSAVE_INTERVAL": "15",
            "PAUSE_ON_EMPTY": "true",
            "PUBLIC_SERVER": "false",
            "DEFAULT_PORT": "16261",
            "UDP_PORT": "16262",
        }
        with patch.object(panel, "container_status", return_value="stopped"):
            saved = self.client.post(
                "/api/games/project-zomboid/settings", json={"values": values}
            )
        self.assertEqual(saved.status_code, 200)
        persisted = panel.load_env("project-zomboid")
        self.assertEqual(persisted["MAP_NAMES"], "Muldraugh, KY;West Point")
        self.assertEqual(persisted["ADMIN_PASSWORD"], "AdminPassword123")

        response = self.client.get("/api/games/project-zomboid/settings")
        password_field = next(
            field for field in response.json["settings"] if field["key"] == "ADMIN_PASSWORD"
        )
        self.assertEqual(password_field["value"], "")
        self.assertTrue(password_field["configured"])

        with patch.object(panel, "container_status", return_value="stopped"):
            unchanged_secret = self.client.post(
                "/api/games/project-zomboid/settings", json={"values": {"SERVER_PASSWORD": ""}}
            )
        self.assertEqual(unchanged_secret.status_code, 200)
        self.assertEqual(panel.load_env("project-zomboid")["SERVER_PASSWORD"], "Join123")

    def test_start_requires_required_passwords_and_prevents_duplicate_actions(self):
        (panel.GAMES_DIR / "project-zomboid" / ".env").write_text(
            "SERVER_NAME=QuickStart_PZ\nADMIN_USERNAME=admin\n"
            "MAX_PLAYERS=8\nMAP_NAMES=Default\nMAX_RAM=1024m\n"
            "AUTOSAVE_INTERVAL=15\nPAUSE_ON_EMPTY=true\nPUBLIC_SERVER=true\n"
            "DEFAULT_PORT=16261\nUDP_PORT=16262\n",
            encoding="utf-8",
        )
        missing = self.client.post("/api/games/project-zomboid/start")
        self.assertEqual(missing.status_code, 400)

        (panel.GAMES_DIR / "project-zomboid" / ".env").write_text(
            "SERVER_NAME=QuickStart_PZ\nSERVER_PASSWORD=\nADMIN_USERNAME=admin\n"
            "ADMIN_PASSWORD=AdminPassword123\nMAX_PLAYERS=8\nMAP_NAMES=Default\n"
            "MAX_RAM=1024m\nAUTOSAVE_INTERVAL=15\nPAUSE_ON_EMPTY=true\n"
            "PUBLIC_SERVER=true\nDEFAULT_PORT=16261\nUDP_PORT=16262\n",
            encoding="utf-8",
        )

        panel.OPERATIONS["project-zomboid"] = {
            "action": "start",
            "status": "running",
            "output": "",
        }
        duplicate = self.client.post("/api/games/project-zomboid/start")
        self.assertEqual(duplicate.status_code, 409)

    def test_configured_ports_follow_saved_values(self):
        game = panel.get_game("project-zomboid")
        self.assertEqual(panel.configured_ports(game), ["16261/udp", "16262/udp"])
        with patch.object(panel, "container_status", return_value="stopped"):
            response = self.client.post(
                "/api/games/project-zomboid/settings",
                json={"values": {
                    "DEFAULT_PORT": "17001",
                    "SERVER_NAME": "QuickStartPZ",
                    "SERVER_PASSWORD": "",
                    "ADMIN_USERNAME": "admin",
                    "ADMIN_PASSWORD": "AdminPassword123",
                }},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(panel.configured_ports(game), ["17001/udp", "16262/udp"])

    def test_mod_lines_are_converted_to_semicolon_format(self):
        values = {
            "SERVER_NAME": "QuickStartPZ",
            "SERVER_PASSWORD": "",
            "ADMIN_USERNAME": "admin",
            "ADMIN_PASSWORD": "AdminPassword123",
            "MOD_NAMES": "SimpleOverhaul\nHydrocraft",
            "MOD_WORKSHOP_IDS": "2160432461\n2685168362",
        }
        with patch.object(panel, "container_status", return_value="stopped"):
            response = self.client.post(
                "/api/games/project-zomboid/settings", json={"values": values}
            )
        self.assertEqual(response.status_code, 200)
        persisted = panel.load_env("project-zomboid")
        self.assertEqual(persisted["MOD_NAMES"], "SimpleOverhaul;Hydrocraft")
        self.assertEqual(persisted["MOD_WORKSHOP_IDS"], "2160432461;2685168362")

    def test_mod_ids_reject_non_numeric_values(self):
        values = {
            "SERVER_NAME": "QuickStartPZ",
            "SERVER_PASSWORD": "",
            "ADMIN_USERNAME": "admin",
            "ADMIN_PASSWORD": "AdminPassword123",
            "MOD_WORKSHOP_IDS": "not-an-id",
        }
        with patch.object(panel, "container_status", return_value="stopped"):
            response = self.client.post(
                "/api/games/project-zomboid/settings", json={"values": values}
            )
        self.assertEqual(response.status_code, 400)

    def test_cover_is_auto_detected_without_meta_entry(self):
        game_dir = panel.GAMES_DIR / "project-zomboid"
        (game_dir / "cover.png").write_bytes(b"png-bytes")
        metadata = json.loads((game_dir / "meta.json").read_text(encoding="utf-8"))
        metadata.pop("cover", None)
        (game_dir / "meta.json").write_text(json.dumps(metadata), encoding="utf-8")
        with patch.object(panel, "container_status", return_value="stopped"):
            game = next(
                item for item in self.client.get("/api/games").json
                if item["slug"] == "project-zomboid"
            )
        self.assertEqual(game["coverUrl"], "/covers/project-zomboid/cover.png")
        cover = self.client.get(game["coverUrl"])
        self.assertEqual(cover.data, b"png-bytes")
        cover.close()

    def test_dashboard_and_authenticated_game_cover_are_available(self):
        game_dir = panel.GAMES_DIR / "project-zomboid"
        (game_dir / "cover.svg").write_text("<svg/>", encoding="utf-8")
        with patch.object(panel, "container_status", return_value="stopped"):
            dashboard = self.client.get("/")
            game = next(
                item for item in self.client.get("/api/games").json
                if item["slug"] == "project-zomboid"
            )
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"QuickStart", dashboard.data)
        self.assertEqual(game["coverUrl"], "/covers/project-zomboid/cover.svg")
        cover = self.client.get(game["coverUrl"])
        self.assertEqual(cover.status_code, 200)
        self.assertEqual(cover.data, b"<svg/>")
        cover.close()


if __name__ == "__main__":
    unittest.main()
