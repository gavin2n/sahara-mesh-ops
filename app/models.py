"""Pydantic models for Convoy Mesh Ops API and configuration blueprints."""
from __future__ import annotations

import base64
from typing import Any, Dict, List, Literal, Optional, Tuple

from meshtastic.protobuf import config_pb2
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


OperatingMode = Literal["public_convoy", "offgrid_secure"]
CadenceKey = Literal["normal", "battery_saver", "solar_stationary"]
ModemPreset = Literal[
    "LONG_FAST",
    "MEDIUM_FAST",
    "MEDIUM_SLOW",
    "LONG_MODERATE",
    "SHORT_FAST",
    "SHORT_SLOW",
]
RestoreMode = Literal["settings_only", "full_with_keys"]
TransportType = Literal["serial", "tcp", "ble", "demo"]


class GpsPinConfig(BaseModel):
    rx_gpio: int = 39
    tx_gpio: int = 38
    gps_en_gpio: int = 34


class NodeProfile(BaseModel):
    key: str
    label: str
    hw_summary: str
    vehicle_role: str
    device_id: str = ""
    use_case: str = ""
    hardware_class: str = ""
    role_preset: str = ""
    cadence: str = "normal"
    long_name: str = Field(..., min_length=1, max_length=24)
    short_name: str = Field(..., min_length=1, max_length=4)
    role: str = "CLIENT"
    rebroadcast_mode: str = "ALL"
    secure_rebroadcast_mode: str = "LOCAL_ONLY"
    tx_power: int = 0
    rx_boosted_gain: bool = True
    has_gps: bool = True
    gps_mode: str = "ENABLED"
    fixed_position: bool = False
    # Surveyed mast location; no model-level validator so that salvage never drops the whole profile
    fixed_latitude: Optional[float] = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    fixed_longitude: Optional[float] = Field(default=None, ge=-180, le=180, allow_inf_nan=False)
    fixed_altitude: int = Field(default=0, ge=-500, le=10000)
    gps_update_interval: int = 30
    gps_attempt_time: int = 120
    smart_min_dist: int = 100
    smart_min_interval: int = 30
    position_broadcast_secs: int = 900
    device_telemetry_interval: int = 1800
    node_info_broadcast_secs: int = 10800
    led_heartbeat_disabled: bool = False
    is_power_saving: bool = False
    on_battery_shutdown_after_secs: int = 0
    wait_bluetooth_secs: int = 0
    ls_secs: int = 0
    min_wake_secs: int = 0
    neighbor_info_lora: bool = False
    neighbor_info_interval: int = 14400
    store_forward_server: bool = False
    sf_records: int = 200
    sf_history_return_max: int = 25
    sf_history_return_window: int = 240
    sf_heartbeat: bool = False
    tak_role: str = "TeamMember"
    tak_team: str = "Blue"
    screen_on_secs: int = 60
    wifi_enabled_default: bool = False
    wifi_ssid: str = ""
    wifi_psk: str = ""
    range_test_supported: bool = False
    gps_pins: Optional[GpsPinConfig] = None
    favorite_other_convoy_nodes: bool = False
    bound_node_id: str = ""
    bound_public_key_sha256: str = ""
    last_verified_at: str = ""
    last_audit_ready: Optional[bool] = None
    advisories: List[str] = Field(default_factory=list)
    compatibility_warnings: List[str] = Field(default_factory=list)


def _normalise_psk(value: str) -> str:
    """Canonical form of a channel PSK. Error messages never contain the key."""
    s = "".join(value.split())
    if s.lower().startswith("base64:"):
        s = s[7:]
    if not s:
        return ""
    if s.lower() == "default":
        return "AQ=="
    if s.lower() == "none":
        return "none"
    body = s.rstrip("=")
    std = body.replace("-", "+").replace("_", "/")
    try:
        if len(s) - len(body) > 2:
            raise ValueError("bad padding")
        raw = base64.b64decode(std + "=" * (-len(std) % 4), validate=True)
    except ValueError:
        raise ValueError("PSK is not valid base64.") from None
    if len(raw) not in (1, 16, 32):
        raise ValueError(f"PSK must decode to 1, 16 or 32 bytes (got {len(raw)}).")
    return base64.b64encode(raw).decode("ascii")


class FleetBlueprint(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    region: str = "EU_868"
    mode: OperatingMode = "public_convoy"
    convoy_channel_name: str = Field(default="Convoy", min_length=1, max_length=11)
    convoy_psk: str = ""
    public_channel_name: str = Field(default="LongFast", min_length=1, max_length=11)
    public_psk: str = "AQ=="
    channel_num: int = Field(default=1, ge=0, le=104)
    hop_limit: int = Field(default=3, ge=1, le=7)
    public_preset: ModemPreset = "LONG_FAST"
    secure_preset: ModemPreset = "LONG_FAST"
    use_aead: bool = False
    fixed_ble_pin: int = Field(default=749281, ge=100000, le=999999)
    admin_public_key: str = ""
    ignore_mqtt: bool = True
    config_ok_to_mqtt: bool = False
    override_duty_cycle: bool = False
    v4_wifi_enabled: bool = False
    v4_wifi_ssid: str = Field(default="", max_length=32)
    v4_wifi_psk: str = Field(default="", max_length=64)
    profiles: Dict[str, NodeProfile] = Field(default_factory=dict)

    @field_validator("region")
    @classmethod
    def _check_region(cls, value: str) -> str:
        name = value.strip().upper()
        if name not in config_pb2.Config.LoRaConfig.RegionCode.keys():
            raise ValueError("Unknown LoRa region code.")
        return name

    @field_validator("convoy_psk", "public_psk")
    @classmethod
    def _check_psk(cls, value: str) -> str:
        return _normalise_psk(value)


class ConnectionRequest(BaseModel):
    transport: TransportType = "demo"
    port: Optional[str] = None
    host: Optional[str] = None
    tcp_port: int = 4403
    ble_address: Optional[str] = None


class FixedCoordinatesRequest(BaseModel):
    fixed_latitude: Optional[float] = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    fixed_longitude: Optional[float] = Field(default=None, ge=-180, le=180, allow_inf_nan=False)
    fixed_altitude: Optional[int] = Field(default=None, ge=-500, le=10000)

    @model_validator(mode="after")
    def _check_coordinates(self) -> "FixedCoordinatesRequest":
        if (self.fixed_latitude is None) != (self.fixed_longitude is None):
            raise ValueError("Enter both latitude and longitude, or neither.")
        if self.fixed_latitude == 0 and self.fixed_longitude == 0:
            raise ValueError("0,0 is not a valid fixed position.")
        return self

    def coordinate_update(self) -> Optional[Tuple[Optional[float], Optional[float], int]]:
        """None keeps the stored coordinates; (None, None, 0) clears them."""
        if not {"fixed_latitude", "fixed_longitude"} & self.model_fields_set:
            return None
        if self.fixed_latitude is None:
            return (None, None, 0)
        return (self.fixed_latitude, self.fixed_longitude, self.fixed_altitude or 0)


class ProvisionRequest(FixedCoordinatesRequest):
    profile_key: str
    mode: Optional[OperatingMode] = None
    override_long_name: Optional[str] = None
    override_short_name: Optional[str] = None
    auto_backup: bool = True
    favorite_node_ids: List[str] = Field(default_factory=list)
    set_admin_key: bool = True
    apply_v4_gps_pins: bool = False
    v4_wifi_enabled: Optional[bool] = None
    v4_wifi_ssid: Optional[str] = None
    v4_wifi_psk: Optional[str] = None
    device_id: Optional[str] = None
    use_case: Optional[str] = None
    hardware_class: Optional[str] = None
    role_preset: Optional[str] = None
    role: Optional[str] = None
    rebroadcast_mode: Optional[str] = None
    tx_power: Optional[int] = Field(default=None, ge=0, le=30)
    rx_boosted_gain: Optional[bool] = None
    has_gps: Optional[bool] = None
    fixed_position: Optional[bool] = None
    gps_attempt_time: Optional[int] = Field(default=None, ge=0, le=3600)
    cadence: Optional[CadenceKey] = None
    store_forward_server: Optional[bool] = None
    is_power_saving: Optional[bool] = None
    on_battery_shutdown_after_secs: Optional[int] = Field(default=None, ge=0, le=86400)
    screen_on_secs: Optional[int] = Field(default=None, ge=0, le=3600)
    led_heartbeat_disabled: Optional[bool] = None
    node_info_broadcast_secs: Optional[int] = Field(default=None, ge=0, le=86400)


class ProfileCreateRequest(FixedCoordinatesRequest):
    key: Optional[str] = None
    label: Optional[str] = None
    device_id: Optional[str] = None
    use_case: Optional[str] = None
    hardware_class: str = "gps_handheld"
    role_preset: Optional[str] = None
    role: Optional[str] = None
    long_name: Optional[str] = Field(default=None, max_length=24)
    short_name: Optional[str] = Field(default=None, max_length=4)
    tx_power: Optional[int] = Field(default=None, ge=0, le=30)
    rx_boosted_gain: Optional[bool] = None
    has_gps: Optional[bool] = None
    fixed_position: Optional[bool] = None
    gps_attempt_time: Optional[int] = Field(default=None, ge=0, le=3600)
    cadence: Optional[CadenceKey] = None
    rebroadcast_mode: Optional[Literal["ALL", "LOCAL_ONLY", "NONE"]] = None
    store_forward_server: Optional[bool] = None
    is_power_saving: Optional[bool] = None
    on_battery_shutdown_after_secs: Optional[int] = Field(default=None, ge=0, le=86400)
    screen_on_secs: Optional[int] = Field(default=None, ge=0, le=3600)
    led_heartbeat_disabled: Optional[bool] = None
    node_info_broadcast_secs: Optional[int] = Field(default=None, ge=0, le=86400)


class ProfileUpdateRequest(FixedCoordinatesRequest):
    label: Optional[str] = None
    device_id: Optional[str] = None
    use_case: Optional[str] = None
    hardware_class: Optional[str] = None
    role_preset: Optional[str] = None
    role: Optional[str] = None
    long_name: Optional[str] = Field(default=None, max_length=24)
    short_name: Optional[str] = Field(default=None, max_length=4)
    tx_power: Optional[int] = Field(default=None, ge=0, le=30)
    rx_boosted_gain: Optional[bool] = None
    has_gps: Optional[bool] = None
    fixed_position: Optional[bool] = None
    gps_attempt_time: Optional[int] = Field(default=None, ge=0, le=3600)
    cadence: Optional[CadenceKey] = None
    rebroadcast_mode: Optional[Literal["ALL", "LOCAL_ONLY", "NONE"]] = None
    store_forward_server: Optional[bool] = None
    is_power_saving: Optional[bool] = None
    on_battery_shutdown_after_secs: Optional[int] = Field(default=None, ge=0, le=86400)
    screen_on_secs: Optional[int] = Field(default=None, ge=0, le=3600)
    led_heartbeat_disabled: Optional[bool] = None
    node_info_broadcast_secs: Optional[int] = Field(default=None, ge=0, le=86400)


class AuditRequest(BaseModel):
    profile_key: str
    mode: Optional[OperatingMode] = None


class ModeSwitchRequest(BaseModel):
    target: Literal["local", "ota_fleet"] = "local"
    mode: OperatingMode
    preset: Optional[ModemPreset] = None
    use_aead: Optional[bool] = None
    node_ids: List[str] = Field(default_factory=list)


class ResetRequest(BaseModel):
    confirm_phrase: str = ""
    wipe_keys: bool = False


class BackupCreateRequest(BaseModel):
    label: str = "manual"
    profile_key: Optional[str] = None


class BackupDiffRequest(BaseModel):
    file_a: str
    file_b: str


class RestoreRequest(BaseModel):
    filename: str
    mode: RestoreMode = "settings_only"
    confirm_key_overwrite: bool = False


class MessageSendRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=220)
    channel: int = Field(default=0, ge=0, le=7)
    destination: str = "^all"
    want_ack: bool = True


class TracerouteRequest(BaseModel):
    destination: str
    hop_limit: int = Field(default=3, ge=1, le=7)


class BindNodeRequest(BaseModel):
    profile_key: str
    node_id: str = ""
    public_key_sha256: str = ""


class NodeInfoRequest(BaseModel):
    destination: str


class ConvoyExerciseRequest(BaseModel):
    node_ids: List[str] = Field(default_factory=list)


class TelemetryPollRequest(BaseModel):
    destination: str = "^local"
    telemetry_type: Literal["device_metrics", "local_stats", "environment_metrics", "power_metrics"] = "device_metrics"


class RangeTestControlRequest(BaseModel):
    enabled: bool = True
    save: bool = False
    sender_interval: int = Field(default=0, ge=0, le=600)
    clear_on_reboot: bool = False


class V4PullRequest(BaseModel):
    host: str = Field(default="meshtastic.local", max_length=253)
    scheme: Literal["http", "https"] = "http"
    timeout_secs: float = Field(default=8.0, ge=1.0, le=30.0)


class StoreForwardRequest(BaseModel):
    server_node_id: Optional[str] = None
    window_mins: int = Field(default=240, ge=1, le=1440)


class PacketFilter(BaseModel):
    portnum: Optional[str] = None
    channel: Optional[int] = None
    node_id: Optional[str] = None
    search: Optional[str] = None
    limit: int = 200


class ChannelUrlRequest(BaseModel):
    mode: OperatingMode = "public_convoy"
    include_public: bool = True


class GenericActionResult(BaseModel):
    ok: bool
    message: str
    data: Dict[str, Any] = Field(default_factory=dict)
