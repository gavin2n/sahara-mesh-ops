"""Tests for YAML backup vault, Key-Guard mismatch blocking, and unified diff."""
from pathlib import Path

from app.backups import diff_backups, list_backups, prepare_restore, read_backup, save_backup


def test_legacy_module_defaults_are_expanded(tmp_path: Path):
    cfg = {"modules": {"range_test": {}, "mqtt": {"address": "x"}, "tak": {}, "future": {"a": 1}}}
    meta = save_backup(cfg, {"node_id": "!aaaa1111"}, backups_dir=tmp_path)
    for mode in ("settings_only", "full_with_keys"):
        _, _, out, _ = prepare_restore(
            meta["filename"], {}, restore_mode=mode, confirm_key_overwrite=True, backups_dir=tmp_path
        )
        mods = out["modules"]
        assert mods["range_test"]["enabled"] is False and mods["range_test"]["sender"] == 0
        assert mods["mqtt"]["enabled"] is False and mods["mqtt"]["address"] == "x"
        assert mods["future"] == {"a": 1}
        assert "tak" not in mods and "neighbor_info" not in mods
    assert read_backup(meta["filename"], tmp_path)["config"] == cfg


def test_backup_vault_and_key_guard(tmp_path: Path):
    cfg_a = {
        "owner": "LEAD-V4",
        "owner_short": "LEAD",
        "lora": {"region": "EU_868", "channel_num": 1, "tx_power": 22},
        "security": {"public_key": "PUB_KEY_ALPHA==", "private_key": "PRIV_KEY_ALPHA=="},
    }
    cfg_b = {
        "owner": "VEH2-T114",
        "owner_short": "VEH2",
        "lora": {"region": "EU_868", "channel_num": 1, "tx_power": 0},
        "security": {"public_key": "PUB_KEY_ALPHA==", "private_key": "PRIV_KEY_ALPHA=="},
    }
    meta_a = save_backup(cfg_a, {"node_id": "!aaaa1111", "short_name": "LEAD", "public_key": "PUB_KEY_ALPHA=="}, label="base", backups_dir=tmp_path)
    meta_b = save_backup(cfg_b, {"node_id": "!bbbb2222", "short_name": "VEH2", "public_key": "PUB_KEY_ALPHA=="}, label="veh2", backups_dir=tmp_path)

    all_bks = list_backups(tmp_path)
    assert len(all_bks) == 2
    assert read_backup(meta_a["filename"], tmp_path)["config"]["owner"] == "LEAD-V4"

    diff = diff_backups(meta_a["filename"], meta_b["filename"], tmp_path)
    assert diff["has_changes"] is True
    assert "tx_power: 22" in diff["diff"]
    assert "tx_power: 0" in diff["diff"]

    # Settings-only restore strips private_key, public_key, and owner
    ok, _, sanitized, guard = prepare_restore(
        meta_a["filename"],
        {"node_id": "!cccc3333", "public_key": "DIFFERENT_KEY=="},
        restore_mode="settings_only",
        backups_dir=tmp_path,
    )
    assert ok is True
    assert sanitized is not None
    assert "private_key" not in sanitized["security"]
    assert "public_key" not in sanitized["security"]
    assert "owner" not in sanitized
    assert guard["identity_match"] is False

    # Full restore BLOCKED on mismatched key without explicit override
    ok_blk, msg_blk, cfg_blk, _ = prepare_restore(
        meta_a["filename"],
        {"node_id": "!cccc3333", "public_key": "DIFFERENT_KEY=="},
        restore_mode="full_with_keys",
        confirm_key_overwrite=False,
        backups_dir=tmp_path,
    )
    assert ok_blk is False
    assert cfg_blk is None
    assert "BLOCKED" in msg_blk

    # Full restore ALLOWED with matching key OR explicit confirmation
    ok_match, _, cfg_match, _ = prepare_restore(
        meta_a["filename"],
        {"node_id": "!aaaa1111", "public_key": "PUB_KEY_ALPHA=="},
        restore_mode="full_with_keys",
        backups_dir=tmp_path,
    )
    assert ok_match is True
    assert cfg_match["security"]["private_key"] == "PRIV_KEY_ALPHA=="
