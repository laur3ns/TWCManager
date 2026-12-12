"""Unit tests for the load control in TWCManager.py (no hardware needed)."""
import os

import pytest


# Settings this test file was written for. If a setting changes, check the
# expected values below.
def test_settings(twc):
    assert twc['mainFuseAmps'] == 25
    assert twc['wiringMaxAmpsAllTWCs'] == 25
    assert twc['failSafeAmps'] == 6
    assert twc['idleOfferAmps'] == 16
    assert twc['idleOfferSteps'] == [6, 10, 16]


# --- Budget: mainFuseAmps - highest phase + chargers, within limits ---------

@pytest.mark.parametrize('current_max, chargers, expected', [
    (2, 0, 23),       # idle house
    (0, 0, 25),       # capped at wiringMaxAmpsAllTWCs
    (22, 10, 13),     # chargers' own draw is added back
    (-2, 16, 25),     # export (home battery): still capped at 25
    (25, 0, 0),       # exactly 0 is a valid result
    (30, 0, 0),       # overload: floored at minBudgetAmps (0)
])
def test_budget(twc, current_max, chargers, expected):
    assert twc['calc_max_amps_to_divide'](current_max, chargers) == expected


def test_budget_floor_when_min_budget_set(twc):
    twc['minBudgetAmps'] = 6
    assert twc['calc_max_amps_to_divide'](30, 0) == 6


def test_budget_none_without_meter_data(twc):
    assert twc['calc_max_amps_to_divide'](None, 0) is None


# --- Meter file --------------------------------------------------------------

def test_meter_fresh(twc, meter):
    meter(5.5)
    assert twc['read_dsmr_current_max']() == 5.5


@pytest.mark.parametrize('value', [-0.01, -0.17, -20])
def test_meter_negative_is_export_and_valid(twc, meter, value):
    meter(value)
    assert twc['read_dsmr_current_max']() == value


@pytest.mark.parametrize('value', [-150, 250, 'abc', None])
def test_meter_invalid_values(twc, meter, value):
    meter(value)
    assert twc['read_dsmr_current_max']() is None


def test_meter_stale(twc, meter):
    meter(5, age=30)
    assert twc['read_dsmr_current_max']() is None


def test_meter_missing_or_corrupt(twc):
    assert twc['read_dsmr_current_max']() is None
    with open(twc['dsmrState'], 'w') as f:
        f.write('{bad json')
    assert twc['read_dsmr_current_max']() is None


# --- Fail safe and budget updates (check_green_energy) ----------------------

def test_fail_safe_6A_on_missing_data(twc):
    twc['maxAmpsToDivideAmongSlaves'] = 20
    twc['check_green_energy']()
    assert twc['maxAmpsToDivideAmongSlaves'] == 6
    assert twc['meterFailSafe'] is True


def test_fail_safe_6A_on_stale_data(twc, meter):
    meter(5, age=60)
    twc['maxAmpsToDivideAmongSlaves'] = 20
    twc['check_green_energy']()
    assert twc['maxAmpsToDivideAmongSlaves'] == 6


def test_no_fail_safe_on_small_export(twc, meter):
    meter(-0.01)
    twc['twcAmps'] = 16
    twc['maxAmpsToDivideAmongSlaves'] = 25
    twc['check_green_energy']()
    assert twc['maxAmpsToDivideAmongSlaves'] == 25
    assert twc['meterFailSafe'] is False


def test_decrease_at_once_increase_after_delay(twc, meter):
    twc['maxAmpsToDivideAmongSlaves'] = 6
    meter(10)
    twc['twcAmps'] = 6
    twc['check_green_energy']()                    # 21A possible, wait
    assert twc['maxAmpsToDivideAmongSlaves'] == 6
    twc['timeIncreaseFirstSeen'] -= 11             # delay passed
    twc['check_green_energy']()
    assert twc['maxAmpsToDivideAmongSlaves'] == 21
    meter(30)
    twc['twcAmps'] = 21
    twc['check_green_energy']()                    # 16A: decrease at once
    assert twc['maxAmpsToDivideAmongSlaves'] == 16


# --- Two-charger split (calc_share) ------------------------------------------

def test_split_one_charging_other_idle(twc):
    # Left draws 16.6A; Right idle gets what is left.
    assert twc['calc_share'](25, [16.6]) == (pytest.approx(8.4), 2)
    # Left (charging) while Right draws nothing: full budget.
    assert twc['calc_share'](25, [0]) == (25, 1)


def test_split_both_charging_fair_share(twc):
    # Both charge: each gets at most half of the budget.
    amps, cars = twc['calc_share'](25, [10])
    assert cars == 2 and amps == 12.5
    amps, cars = twc['calc_share'](25, [20])
    assert amps == 5


def test_split_never_exceeds_budget_in_steady_state(twc):
    for budget in (6, 12.5, 18, 25):
        for other in (0, 3, 6, 10, 16, 25):
            amps, _ = twc['calc_share'](budget, [other])
            assert amps + other <= budget + 1e-9 or amps <= 0


# --- Idle offer steps (calc_idle_offer) --------------------------------------

def idle(twc, desired, last, seen=0, now=1000, actual=0.0):
    return twc['calc_idle_offer'](desired, actual, 6, last, seen, now)


def test_idle_offer_capped_at_16A(twc):
    assert idle(twc, 25, last=-1) == (16, 0)


@pytest.mark.parametrize('desired, expected', [
    (7.1, 6), (8.4, 6), (9.9, 6), (10, 10), (15.9, 10), (16, 16),
])
def test_idle_offer_rounds_down_to_steps(twc, desired, expected):
    assert idle(twc, desired, last=16) == (expected, 0)


def test_idle_offer_stable_while_remainder_moves(twc):
    last, seen = 6, 0
    for desired in (7.1, 8.0, 7.4, 8.3, 7.9):
        last, seen = idle(twc, desired, last, seen)
        assert last == 6


def test_idle_offer_increase_waits_5_minutes(twc):
    offer, seen = idle(twc, 25, last=6, now=1000)
    assert offer == 6 and seen == 1000
    offer, seen = idle(twc, 25, last=6, seen=seen, now=1299)
    assert offer == 6
    offer, seen = idle(twc, 25, last=6, seen=seen, now=1300)
    assert offer == 16 and seen == 0


def test_idle_offer_decrease_at_once(twc):
    assert idle(twc, 12, last=16) == (10, 0)


def test_idle_offer_below_minimum_left_to_caller(twc):
    assert idle(twc, 5, last=6) == (5, 0)


def test_charging_twc_not_changed(twc):
    assert idle(twc, 25, last=25, actual=16.6) == (25, 0)


# --- Lead TWC when the budget is too small for all cars ----------------------

class FakeTWC:
    def __init__(self, amps):
        self.reportedAmpsActual = amps


def test_lead_is_charging_twc(twc):
    a, b = FakeTWC(0), FakeTWC(8)
    twc['slaveTWCRoundRobin'][:] = [a, b]
    assert twc['lead_slave_twc']() is b


def test_lead_is_first_when_none_charging(twc):
    a, b = FakeTWC(0), FakeTWC(0)
    twc['slaveTWCRoundRobin'][:] = [a, b]
    assert twc['lead_slave_twc']() is a


# --- Alerts -------------------------------------------------------------------

def test_fail_safe_alert_only_after_5_minutes(twc):
    twc['check_green_energy']()
    assert twc['alerts'] == []
    twc['meterFailSafeSince'] -= 301
    twc['check_green_energy']()
    assert [a[0] for a in twc['alerts']] == ['failsafe']


def test_fail_safe_timer_resets_on_good_data(twc, meter):
    twc['check_green_energy']()
    assert twc['meterFailSafeSince'] > 0
    meter(5)
    twc['check_green_energy']()
    assert twc['meterFailSafeSince'] == 0


# --- Meter file path: new path or old path, whichever is newer ---------------

def test_dsmr_path_new_only(twc, meter):
    meter(5)
    assert twc['dsmr_state_path']() == twc['dsmrState']


def test_dsmr_path_old_only(twc):
    legacy = twc['dsmrStateLegacy']
    with open(legacy, 'w') as f:
        f.write('{"state": {"current_max": 7}}')
    assert twc['dsmr_state_path']() == legacy
    assert twc['read_dsmr_current_max']() == 7


def test_dsmr_path_newer_wins(twc, meter):
    legacy = twc['dsmrStateLegacy']
    with open(legacy, 'w') as f:
        f.write('{"state": {"current_max": 7}}')
    meter(5, age=60)  # new path stale, old path fresh: use old
    assert twc['read_dsmr_current_max']() == 7
    meter(5)
    t = os.path.getmtime(twc['dsmrState']) - 30
    os.utime(legacy, (t, t))  # now the new path is newer
    assert twc['read_dsmr_current_max']() == 5


def test_dsmr_path_none_exists(twc):
    assert twc['dsmr_state_path']() == twc['dsmrState']
    assert twc['read_dsmr_current_max']() is None
