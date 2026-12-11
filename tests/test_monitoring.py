import pytest
from conftest import ScriptedSession

from pylontech_tools import BatteryClient, ProtocolError, UnsupportedCommand
from pylontech_tools.parsers import (
    parse_getpwr,
    parse_info,
    parse_pwr,
    parse_system_pwr,
    parse_unit,
    slice_cells,
)
from pylontech_tools.profiles import monitoring_profile
from pylontech_tools.protocol import Response

PWR = (
    "pwr\n\r@\r\nPower Volt Curr Tempr Base.St Volt.St Curr.St Temp.St Coulomb FutureField\r\n"
    "1 50000 -2000 -5000 Dischg Normal Normal Low 50% novel\r\n"
    "2 50000 1234 25000 Charge High Normal Normal 55% other\r\n\rpylon_debug>"
)
GETPWR = (
    "getpwr\n\r@\r\n50000# -2000# -5000# 100000# Dischg# Normal# Normal# Low#\r\n"
    "3101# 20000# Normal# Normal#\r\n3102# -3000# High# Low#\r\n"
    "Command completed successfully\r\n\r$$\r\n\rpylon_debug>"
)

# Constructed example: labels follow the protocol, values and address are invented.
PWR_LABELED = (
    "pwr\n\r@\r\r\n ----------------------------\r\r\n Power  8\r\r\n"
    " Voltage : 51000 mV\r\r\n Current : -4000 mA\r\r\n"
    " Temperature : -2000 mC\r\r\n Coulomb : 40 %\r\r\n"
    " Total Coulomb : 120000 mAH\r\r\n Basic Status : Dischg\r\r\n"
    " Volt Status : Normal\r\r\n Current Status : Normal\r\r\n"
    " Tmpr. Status : Normal\r\r\n Coul. Status : Normal\r\r\n"
    " Soh. Status : Normal\r\r\n Heater Status : OFF\r\r\n"
    " Protect ENA : BOV BUV\r\r\n Bat Events : 0x0\r\r\n"
    " Power Events : 0x0\r\r\n System Fault : 0x0\r\r\n"
    " Future field : SYNTHETIC_VALUE\r\r\n ----------------------------\r\n"
    "\rCommand completed successfully\r\n\r$$\r\n\rpylon_debug>"
)


def test_pwr_units_unknown_columns_and_alarms():
    modules = parse_pwr(PWR)
    assert len(modules) == 2
    assert modules[0].voltage_v == 50
    assert modules[0].current_a == -2
    assert modules[0].temperature_c == -5
    assert modules[0].soc_pct == 50
    assert modules[0].raw["FutureField"] == "novel"
    assert modules[0].alarms[0].code == "Low"
    assert modules[1].alarms[0].severity == "warning"


def test_labeled_pwr_preserves_module_address_units_statuses_and_raw_fields(caplog):
    import logging

    with caplog.at_level(logging.DEBUG, logger="pylontech_tools.parsers"):
        modules = parse_pwr(PWR_LABELED)
    assert len(modules) == 1
    module = modules[0]
    assert module.address == 8
    assert module.voltage_v == 51
    assert module.current_a == -4
    assert module.temperature_c == -2
    assert module.soc_pct == 40
    assert module.capacity_ah == 120
    assert module.states == {
        "Base.St": "Dischg",
        "Volt.St": "Normal",
        "Curr.St": "Normal",
        "Temp.St": "Normal",
        "Coul.St": "Normal",
        "Soh.St": "Normal",
        "H.St": "OFF",
    }
    assert not module.alarms
    assert module.raw["Power"] == "8"
    assert module.raw["Voltage"] == "51000 mV"
    assert module.raw["Heater Status"] == "OFF"
    assert module.raw["Protect ENA"] == "BOV BUV"
    assert module.raw["System Fault"] == "0x0"
    assert module.raw["Future field"] == "SYNTHETIC_VALUE"
    assert "Parsed pwr format=labeled module_count=1" in caplog.text
    assert "SYNTHETIC_VALUE" not in caplog.text


def test_labeled_pwr_optional_fields_remain_absent():
    module = parse_pwr("Power 8\r\r\nVoltage : 51000 mV\r\r\n")[0]
    assert module.address == 8 and module.voltage_v == 51
    assert module.current_a is None and module.temperature_c is None
    assert module.soc_pct is None and module.capacity_ah is None
    assert not module.states and not module.alarms


@pytest.mark.parametrize(
    "text",
    [
        "Voltage : 51000 mV",
        "Power other\nVoltage : 51000 mV",
        "Power 8\nCurrent : -4000 mA",
        "Power 8\nVoltage : unknown",
    ],
)
def test_malformed_labeled_pwr_is_not_a_successful_empty_module(text):
    with pytest.raises(ProtocolError) as error:
        parse_pwr(text)
    assert error.value.response == text


def test_labeled_pwr_blocks_do_not_mix_module_fields():
    modules = parse_pwr(
        "Power 8\nVoltage : 51000 mV\nCurrent : -4000 mA\nPower 9\nVoltage : 52000 mV\n"
    )
    assert [module.address for module in modules] == [8, 9]
    assert [module.voltage_v for module in modules] == [51, 52]
    assert modules[0].current_a == -4 and modules[1].current_a is None


@pytest.mark.parametrize(
    "label,value,key,severity",
    [
        ("Volt Status", "High", "Volt.St", "warning"),
        ("Current Status", "DOC", "Curr.St", "error"),
        ("Tmpr. Status", "NewFault", "Temp.St", "unknown"),
    ],
)
def test_labeled_pwr_statuses_feed_existing_alarm_mapping(label, value, key, severity):
    module = parse_pwr(PWR_LABELED.replace(f"{label} : Normal", f"{label} : {value}"))[0]
    assert module.states[key] == value
    assert any(
        a.source == f"module.{key}" and a.code == value and a.severity == severity
        for a in module.alarms
    )


@pytest.mark.parametrize("capacity,expected", [(None, 120), (0, 0), (130000, 130)])
def test_single_labeled_module_snapshot_uses_connected_console_and_capacity_fallback(
    replay, capacity, expected
):
    detailed = (
        "getpwr\n\r@\r\r\nVoltage : 52000 mV\r\r\nCurrent : -3000 mA\r\r\n"
        "Temperature : 10000 mC\r\r\n"
        + (f"Total Coulomb : {capacity} mAH\r\r\n" if capacity is not None else "")
        + "Battery Volt Curr Tempr Base State Volt. State Curr. State Temp. State Coulomb\r\r\n"
        "0 3201 -3000 15000 Dischg Normal Normal Normal 45%\r\r\n\rpylon_debug>"
    )
    unsupported = "pwrsys\n\r@\r\r\nUnknown command 'pwrsys' - try 'help'\r\n\rpylon_debug>"
    session, transport = replay(
        [
            (b"getpwr\n", detailed),
            (b"pwr\n", PWR_LABELED),
            (b"pwrsys\n", unsupported),
            (b"cmdquit\n", "cmdquit\n\r"),
        ]
    )
    with BatteryClient(session=session, profile="generic") as client:
        snapshot = client.snapshot()
    assert len(snapshot.modules) == 1
    module = snapshot.modules[0]
    assert module.address == 8
    assert module.voltage_v == 52 and module.current_a == -3
    assert module.soc_pct == 40 and module.capacity_ah == expected
    assert module.states["Base.St"] == "Dischg"
    assert module.cells[0].voltage_v == 3.201
    assert module.recommended_charge_a is None
    assert snapshot.raw_responses["pwrsys"] == unsupported
    assert snapshot.raw_responses["pwr"] == PWR_LABELED
    assert module.raw["Future field"] == "SYNTHETIC_VALUE"
    assert transport.writes == [b"getpwr\n", b"pwr\n", b"pwrsys\n", b"cmdquit\n"]
    assert transport.closed and not transport.exchanges


def test_explicit_labeled_module_selection_keeps_addressed_queries():
    session = ScriptedSession(
        [
            ("getpwr 8", Response(GETPWR, "prompt")),
            ("pwr 8", Response(PWR_LABELED, "prompt")),
            ("pwrsys 8", Response("Recommend chg current : 10000", "prompt")),
            ("pwrsys", Response("system Recommend chg current : 20000", "prompt")),
        ]
    )
    snapshot = BatteryClient(session=session, module=8, profile="generic").snapshot()
    assert [module.address for module in snapshot.modules] == [8]
    assert not session.exchanges


def test_getpwr_variable_cells_and_unit_conversion():
    module = parse_getpwr(GETPWR, address=1)
    assert module.voltage_v == 50
    assert module.current_a == -2
    assert module.capacity_ah == 100
    assert len(module.cells) == 2
    assert module.cells[0].voltage_v == 3.101
    assert module.cells[1].temperature_c == -3
    assert module.cells[0].current_a is None
    assert any(alarm.cell == 1 and alarm.code == "High" for alarm in module.alarms)


def test_getpwr_error_bits_cycles_and_unknown_bits():
    code = (1 << 3) | (1 << 14)
    text = GETPWR.replace(
        "Command completed successfully", f"{code}# 7#\r\nCommand completed successfully"
    )
    module = parse_getpwr(text)
    assert module.error_code == code and module.cycle_count == 7
    assert any(a.code == "BMIC ERR" and a.severity == "error" for a in module.alarms)
    assert any(a.code == "Unknown error bit 14" and a.severity == "unknown" for a in module.alarms)


def test_getpwr_labelled_response_with_cell_table():
    text = (
        "Voltage : 50000 mV\r\r\nCurrent : -2000 mA\r\r\nTemperature : 20000 mC\r\r\n"
        "Battery Volt Curr Tempr Base State Volt. State Curr. State Temp. State Coulomb\r\r\n"
        "0 3101 -2000 20000 Dischg Normal Normal Normal 50%\r\r\n"
    )
    module = parse_getpwr(text)
    assert module.current_a == -2
    assert module.cells[0].soc_pct == 50


def test_unknown_state_is_preserved_and_missing_values_are_not_zero():
    module = parse_pwr(PWR.replace("-2000", "----").replace("Low", "NewFault"))[0]
    assert module.current_a is None
    assert module.alarms[0].severity == "unknown"
    assert module.states["Temp.St"] == "NewFault"


def test_info_preserves_new_firmware_fields_and_short_date():
    info = parse_info(
        "Device name : SYNTHETIC_MODEL\r\nBarcode : TEST\r\nRelease Date : 00-01-01\r\nNew field : value"
    )
    assert info.address is None
    assert info.fields["Release Date"] == "00-01-01"
    assert info.fields["New field"] == "value"


def test_snapshot_chain_addressing_and_optional_command():
    session = ScriptedSession(
        [
            ("getpwr", Response(GETPWR, "prompt")),
            ("pwr", Response(PWR, "prompt")),
            ("getpwr 1", Response(GETPWR, "prompt")),
            (
                "pwrsys 1",
                Response(
                    "Recommend chg current : 10000\r\nRecommend dsg current : -20000", "prompt"
                ),
            ),
            ("getpwr 2", Response(GETPWR, "prompt")),
            ("pwrsys 2", UnsupportedCommand("unsupported", response="Invalid command")),
            ("pwrsys", Response("system Recommend chg current : 20000", "prompt")),
        ]
    )
    result = BatteryClient(session=session, profile="generic").snapshot()
    assert result.modules[0].recommended_charge_a == 10
    assert result.modules[0].recommended_discharge_a == -20
    assert result.modules[1].recommended_charge_a is None
    assert result.raw_responses["pwrsys 2"] == "Invalid command"
    assert not session.exchanges


def test_explicit_module_does_not_read_other_module():
    session = ScriptedSession(
        [
            ("getpwr 2", Response(GETPWR, "prompt")),
            (
                "pwr 2",
                Response(
                    PWR.replace("1 50000 -2000 -5000 Dischg Normal Normal Low 50% novel\r\n", ""),
                    "prompt",
                ),
            ),
            ("pwrsys 2", Response("Recommend chg current : 10000", "prompt")),
            ("pwrsys", Response("system Recommend chg current : 20000", "prompt")),
        ]
    )
    result = BatteryClient(session=session, module=2, profile="generic").snapshot()
    assert [module.address for module in result.modules] == [2]
    assert not session.exchanges


def test_malformed_monitoring_fails_without_fabricated_readings():
    with pytest.raises(ProtocolError):
        parse_getpwr("not measurements")
    with pytest.raises(ProtocolError):
        parse_pwr("not a table")


def test_watch_count_and_interval(monkeypatch):
    client = BatteryClient(session=ScriptedSession([]))
    monkeypatch.setattr(client, "snapshot", lambda: "snapshot")
    monkeypatch.setattr("pylontech_tools.client.time.sleep", lambda _: None)
    assert list(client.watch(count=2)) == ["snapshot", "snapshot"]
    with pytest.raises(ValueError):
        next(client.watch(interval=0))


# Constructed sparse rack: unused slots are placeholders, not malformed readings.
PWR_WITH_ABSENT = (
    "pwr\n\r@\r\n"
    "Power Volt Curr Tempr Tlow Thigh Vlow Vhigh Base.St Volt.St Curr.St Temp.St Coulomb Time B.V.St B.T.St\r\n"
    "1 50000 -2000 20000 19000 21000 3100 3200 Dischg Normal Normal Normal 50% 00-01-01 00:00:00 Normal Normal\r\n"
    "2 - - - - - - - Absent - - - - - - -\r\n"
    "3 - - - - - - - Absent - - - - - - -\r\n"
    "4 52000 -1000 22000 21000 23000 3200 3300 Dischg Normal Normal Normal 60% 00-01-01 00:00:00 Normal Normal\r\n"
    "\rpylon_debug>"
)


@pytest.mark.parametrize("header", ["Power", "No"])
def test_pwr_absent_slots_are_not_readings_or_alarms(header, caplog):
    with caplog.at_level("DEBUG", logger="pylontech_tools.parsers"):
        modules = parse_pwr(PWR_WITH_ABSENT.replace("Power Volt", f"{header} Volt"))
    assert [m.address for m in modules] == [1, 4]
    assert [m.voltage_v for m in modules] == [50, 52]
    assert not any(a.code == "Absent" for m in modules for a in m.alarms)
    assert modules[1].raw["Time"] == "00-01-01 00:00:00"
    assert "module_count=2 absent_count=2" in caplog.text


def test_pwr_absent_filter_does_not_hide_malformed_present_module():
    text = PWR_WITH_ABSENT.replace("4 52000", "4 -")
    with pytest.raises(ProtocolError, match="voltage") as error:
        parse_pwr(text)
    assert error.value.response == text


def test_pwr_all_absent_is_an_explicit_failure():
    text = "Power Volt Curr Tempr Base.St\r\n1 - - - Absent\r\n2 - - - Absent"
    with pytest.raises(ProtocolError, match="no present modules"):
        parse_pwr(text)


@pytest.mark.parametrize("mode", ["auto", "parallel"])
def test_sparse_snapshot_never_queries_absent_slots_and_retains_raw_table(mode):
    exchanges = [("getpwr", Response(GETPWR, "prompt"))] if mode == "auto" else []
    exchanges.append(("pwr", Response(PWR_WITH_ABSENT, "prompt")))
    for address in (1, 4):
        exchanges.extend(
            [
                (f"getpwr {address}", Response(GETPWR, "prompt")),
                (f"pwrsys {address}", Response("Recommend chg current : 10000", "prompt")),
            ]
        )
    exchanges.append(("pwrsys", Response("system Recommend chg current : 20000", "prompt")))
    session = ScriptedSession(exchanges)
    snapshot = BatteryClient(session=session, profile="generic", monitoring_mode=mode).snapshot()
    assert [m.address for m in snapshot.modules] == [1, 4]
    assert snapshot.raw_responses["pwr"] == PWR_WITH_ABSENT
    assert snapshot.system.current_a == -4
    assert snapshot.system.voltage_v == 50
    assert not session.exchanges


# Constructed high-voltage tower: four modules of fifteen cells, invented values.
# A tower answers `pwr` with one summary row, `unit` with the module table, and a
# single unaddressed `getpwr` with every cell in the stack.
HV_UNIT = (
    "unit\n\r@\r\nAverageTempr: 20000\r\n"
    "Index  Volt   Curr   Tempr  BTlow  BThigh BVlow  BVhigh Base.St  Volt.St  Temp.St  "
    "CoulombAH                CoulombWH               Time\r\n"
    "1      50100  -1000  20000  20000  21000  3100   3110   Charge  Normal  Normal  "
    "50%  25000 mAH  50%  1250 WH 00-01-01 00:00:00\r\n"
    "2      50120  -1000  20000  20000  21000  3105   3115   Charge  Normal  Normal  "
    "50%  25000 mAH  50%  1250 WH 00-01-01 00:00:00\r\n"
    "3      50140  -1000  21000  21000  22000  3110   3200   Charge  Normal  Normal  "
    "50%  25000 mAH  50%  1250 WH 00-01-01 00:00:00\r\n"
    "4      50110  -1000  20000  20000  21000  3102   3112   Charge  Normal  Normal  "
    "50%  25000 mAH  50%  1250 WH 00-01-01 00:00:00\r\n"
    "Command completed successfully\r\n\r$$\r\n\rpylon>"
)

HV_PWR = (
    "pwr\n\r@\r\nAverageTempr   : 20000\r\nDC Volt        : 200460\r\n"
    "Bat Volt       : 200480\r\n\r\n"
    "Volt   Curr   Tempr  BTlow  BThigh BVlow  BVhigh UTlow  UThigh UVlow  UVhigh  "
    "Base.St  Volt.St  Curr.St  Temp.St  CoulombAH  CoulombWH  Time\r\n"
    "200460 -1000  20000  20000  21000  3100   3200   20000  21000  50100  50140  "
    "Charge  Normal  Normal  Normal  50%  25000 mAH  50%  1250 WH 00-01-01 00:00:00\r\n"
    "Command completed successfully\r\n\r$$\r\n\rpylon>"
)

# Module 3 carries one cell clearly above its neighbours.
HV_CELLS = [3100] * 30 + [3110] * 14 + [3200] + [3102] * 15


def tower_getpwr(cells):
    header = "200460# -1000# 20000# 25000# Charge# Normal# Normal# Normal#\r\n"
    body = "".join(f"{value}# 20000# Normal# Normal#\r\n" for value in cells)
    return f"getpwr\n\r@\r\n{header}{body}Command completed successfully\r\n\r$$\r\n\rpylon>"


def test_unit_parses_tower_modules():
    modules = parse_unit(HV_UNIT)
    assert [module.address for module in modules] == [1, 2, 3, 4]
    assert modules[2].voltage_v == 50.14
    assert modules[2].current_a == -1
    assert modules[2].soc_pct == 50
    assert modules[2].capacity_ah == 25
    assert modules[2].min_cell_voltage_v == 3.11
    assert modules[2].max_cell_voltage_v == 3.2
    assert modules[0].states == {"Base.St": "Charge", "Volt.St": "Normal", "Temp.St": "Normal"}
    assert not modules[0].alarms


def test_unit_rejects_unrecognised_table():
    with pytest.raises(ProtocolError):
        parse_unit("not a unit table")
    with pytest.raises(ProtocolError):
        parse_unit("Index  Volt\nnothing here")
    with pytest.raises(ProtocolError):
        parse_system_pwr("not a summary")


def test_tower_snapshot_splits_cells_per_module():
    session = ScriptedSession(
        [
            ("unit", Response(HV_UNIT, "prompt")),
            ("getpwr", Response(tower_getpwr(HV_CELLS), "prompt")),
            ("pwr", Response(HV_PWR, "prompt")),
        ]
    )
    snapshot = BatteryClient(session=session, profile="PowerCubeHV").snapshot()
    assert [module.address for module in snapshot.modules] == [1, 2, 3, 4]
    assert [len(module.cells) for module in snapshot.modules] == [15, 15, 15, 15]
    # Module 3 keeps only its own cells, so the tower-wide outlier stays local.
    assert snapshot.modules[2].max_cell_voltage_v == 3.2
    assert snapshot.modules[2].max_cell_voltage_index == 14
    assert snapshot.modules[0].max_cell_voltage_v == 3.1
    assert [cell.index for cell in snapshot.modules[2].cells] == list(range(15))
    # Series stack: the summary row is authoritative, not summed currents.
    assert snapshot.system.voltage_v == 200.46
    assert snapshot.system.current_a == -1
    assert "getpwr 1" not in snapshot.raw_responses
    assert not session.exchanges


def test_tower_snapshot_uses_unit_forthe_module_table_only():
    assert monitoring_profile("CMU_A").name == "PowerCubeHV"
    assert monitoring_profile("CMU_A").module_table == "unit"
    assert monitoring_profile("US3000C").module_table == "pwr"
    assert monitoring_profile("generic").cells_per_module is None


def test_slice_cells_beyond_reply_yields_no_cells():
    tower = parse_getpwr(tower_getpwr(HV_CELLS))
    assert len(slice_cells(tower, 45, 15).cells) == 15
    assert slice_cells(tower, 60, 15).cells == []
    assert slice_cells(tower, 0, 0).cells == []
    assert slice_cells(None, 0, 15).cells == []
