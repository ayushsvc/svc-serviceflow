import unittest
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo
from fastapi import HTTPException

from app.services.sla_engine import (
    add_working_minutes,
    as_utc,
    calculate_itil_priority,
    calculate_working_minutes_between,
    evaluate_ticket_sla,
    get_day_working_segments,
    get_effective_sla_start,
    get_zoned_parts,
    parse_time_minutes,
    resolve_priority_targets,
)


class TestSLAEngine(unittest.TestCase):

    def setUp(self):
        # Standard calendar: Mon-Fri 09:00-17:30, lunch break 12:00-13:00 (450 working mins/day)
        self.standard_calendar = {
            "name": "Standard Business Hours",
            "timezone": "UTC",
            "is_24_7": False,
            "workdays": [1, 2, 3, 4, 5],
            "start_time": "09:00",
            "end_time": "17:30",
            "breaks": [{"name": "Lunch", "start": "12:00", "end": "13:00"}],
            "holidays": ["2026-12-25", "2026-01-01"],
            "delayed_start_cutoff": "16:00",
        }

        # 24x7 calendar
        self.critical_24_7_calendar = {
            "name": "24x7 Mission Critical",
            "timezone": "UTC",
            "is_24_7": True,
            "workdays": [1, 2, 3, 4, 5, 6, 7],
            "start_time": "00:00",
            "end_time": "23:59",
            "breaks": [],
            "holidays": [],
            "delayed_start_cutoff": None,
        }

    # ==========================================
    # Pillar 1: ITIL Priority Matrix & VIP Boost
    # ==========================================

    def test_itil_priority_matrix(self):
        # Impact (1=Extensive..5=None) x Urgency (1=Critical..5=Low)
        self.assertEqual(calculate_itil_priority(1, 1, is_vip=False), "P1")
        self.assertEqual(calculate_itil_priority(2, 2, is_vip=False), "P2")
        self.assertEqual(calculate_itil_priority(3, 3, is_vip=False), "P3")
        self.assertEqual(calculate_itil_priority(4, 4, is_vip=False), "P4")
        self.assertEqual(calculate_itil_priority(5, 5, is_vip=False), "P4")

    def test_vip_priority_boost(self):
        # A normal P3 promoted to P2 with VIP boost
        self.assertEqual(calculate_itil_priority(3, 3, is_vip=False), "P3")
        self.assertEqual(calculate_itil_priority(3, 3, is_vip=True), "P2")

        # P2 promoted to P1 with VIP boost
        self.assertEqual(calculate_itil_priority(2, 2, is_vip=True), "P1")

        # P1 capped at P1
        self.assertEqual(calculate_itil_priority(1, 1, is_vip=True), "P1")

    # ==========================================
    # Pillar 2: Working Segments & Breaks
    # ==========================================

    def test_working_segments_exclude_lunch_break(self):
        # Monday (iso_weekday=1)
        segs = get_day_working_segments("2026-06-01", 1, self.standard_calendar)
        # 09:00 (540m) to 12:00 (720m) = 180 mins
        # 13:00 (780m) to 17:30 (1050m) = 270 mins
        # Total = 450 working minutes (7.5 hours)
        self.assertEqual(segs, [(540, 720), (780, 1050)])
        total_mins = sum(end - start for start, end in segs)
        self.assertEqual(total_mins, 450)

    def test_working_segments_exclude_holidays_and_weekends(self):
        # Holiday: Christmas 2026-12-25
        segs_holiday = get_day_working_segments("2026-12-25", 5, self.standard_calendar)
        self.assertEqual(segs_holiday, [])

        # Saturday (iso_weekday=6)
        segs_weekend = get_day_working_segments("2026-06-06", 6, self.standard_calendar)
        self.assertEqual(segs_weekend, [])

    # ==========================================
    # Pillar 3: Delayed-Start Cutoff
    # ==========================================

    def test_delayed_start_cutoff(self):
        # Cutoff is 16:00.
        # Ticket logged Monday 2026-06-01 at 15:30 (before cutoff) -> starts at 15:30
        logged_before = datetime(2026, 6, 1, 15, 30, tzinfo=UTC)
        eff_before = get_effective_sla_start(logged_before, self.standard_calendar)
        self.assertEqual(eff_before, logged_before)

        # Ticket logged Monday 2026-06-01 at 16:15 (after cutoff) -> starts Tuesday 09:00
        logged_after = datetime(2026, 6, 1, 16, 15, tzinfo=UTC)
        eff_after = get_effective_sla_start(logged_after, self.standard_calendar)
        expected_tuesday_open = datetime(2026, 6, 2, 9, 0, tzinfo=UTC)
        self.assertEqual(eff_after, expected_tuesday_open)

    # ==========================================
    # Pillar 4: Minute-Accurate Due Date Arithmetic
    # ==========================================

    def test_add_working_minutes_across_lunch_break(self):
        # Start at Monday 11:30. Add 60 working minutes.
        # 11:30-12:00 uses 30 mins.
        # 12:00-13:00 is lunch break (0 working mins).
        # 13:00-13:30 uses remaining 30 mins.
        # Expected due: 13:30.
        start = datetime(2026, 6, 1, 11, 30, tzinfo=UTC)
        due = add_working_minutes(start, 60, self.standard_calendar)
        self.assertEqual(due, datetime(2026, 6, 1, 13, 30, tzinfo=UTC))

    def test_add_working_minutes_across_weekend(self):
        # Friday 2026-06-05 at 16:30. Add 120 working minutes.
        # Friday 16:30-17:30 uses 60 minutes.
        # Saturday & Sunday are skipped.
        # Monday 2026-06-08 09:00 uses remaining 60 minutes -> reaches 10:00.
        start_friday = datetime(2026, 6, 5, 16, 30, tzinfo=UTC)
        due = add_working_minutes(start_friday, 120, self.standard_calendar)
        self.assertEqual(due, datetime(2026, 6, 8, 10, 0, tzinfo=UTC))

    def test_add_working_minutes_24_7(self):
        # 24x7 calendar adds straight clock minutes without skipping
        start = datetime(2026, 6, 5, 23, 0, tzinfo=UTC)
        due = add_working_minutes(start, 120, self.critical_24_7_calendar)
        self.assertEqual(due, datetime(2026, 6, 6, 1, 0, tzinfo=UTC))

    # ==========================================
    # Pillar 5: Hold / Pause Interval Math
    # ==========================================

    def test_calculate_working_minutes_with_holds(self):
        # Start Monday 09:00, End Monday 17:00 (Normally 7 hrs = 420 working mins without lunch, or 390 mins with 1hr lunch)
        from_dt = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
        to_dt = datetime(2026, 6, 1, 17, 0, tzinfo=UTC)

        # Without holds: 09:00-12:00 (180m) + 13:00-17:00 (240m) = 420 minutes
        mins_no_hold = calculate_working_minutes_between(from_dt, to_dt, self.standard_calendar, hold_intervals=[])
        self.assertEqual(mins_no_hold, 420.0)

        # Hold from 10:00 to 11:30 (90 minutes paused)
        hold = {
            "start_time": datetime(2026, 6, 1, 10, 0, tzinfo=UTC),
            "end_time": datetime(2026, 6, 1, 11, 30, tzinfo=UTC),
        }
        mins_with_hold = calculate_working_minutes_between(from_dt, to_dt, self.standard_calendar, hold_intervals=[hold])
        self.assertEqual(mins_with_hold, 330.0)  # 420 - 90 = 330 minutes

    # ==========================================
    # Pillar 6: Multi-Stage Escalation & Health Evaluation
    # ==========================================

    def test_evaluate_ticket_sla_health_stages(self):
        class MockPolicy:
            priorities_config = {
                "P1": {"response_minutes": 30, "resolution_minutes": 120},
            }
            warning1_pct = 50.0
            warning2_pct = 75.0
            extend_to_eod = False

        class MockTicket:
            priority_code = "P1"
            status = "ASSIGNED"
            opened_at = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
            sla_effective_start_at = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
            first_responded_at = datetime(2026, 6, 1, 9, 10, tzinfo=UTC)
            solved_at = None
            closed_at = None

        policy = MockPolicy()
        ticket = MockTicket()

        # At 09:20 (20 working minutes elapsed out of 120m target = 16.7%) -> on_track
        now_early = datetime(2026, 6, 1, 9, 20, tzinfo=UTC)
        eval_early = evaluate_ticket_sla(ticket, policy, self.standard_calendar, now_dt=now_early)
        self.assertEqual(eval_early["sla_health"], "on_track")
        self.assertFalse(eval_early["resolution"]["breached"])

        # At 10:10 (70 working minutes elapsed out of 120m target = 58.3%) -> warning_1 (50% warning)
        now_warn1 = datetime(2026, 6, 1, 10, 10, tzinfo=UTC)
        eval_warn1 = evaluate_ticket_sla(ticket, policy, self.standard_calendar, now_dt=now_warn1)
        self.assertEqual(eval_warn1["sla_health"], "warning_1")

        # At 10:40 (100 working minutes elapsed out of 120m target = 83.3%) -> warning_2 (75% warning)
        now_warn2 = datetime(2026, 6, 1, 10, 40, tzinfo=UTC)
        eval_warn2 = evaluate_ticket_sla(ticket, policy, self.standard_calendar, now_dt=now_warn2)
        self.assertEqual(eval_warn2["sla_health"], "warning_2")

        # At 11:15 (135 working minutes elapsed out of 120m target > 100%) -> breached
        now_breach = datetime(2026, 6, 1, 11, 15, tzinfo=UTC)
        eval_breach = evaluate_ticket_sla(ticket, policy, self.standard_calendar, now_dt=now_breach)
        self.assertEqual(eval_breach["sla_health"], "breached")
        self.assertTrue(eval_breach["resolution"]["breached"])

    def test_resolve_priority_targets_accepts_both_key_styles_and_policy_fallback(self):
        class PolicyShortKeys:
            tto_minutes = 45
            ttr_minutes = 300
            priorities_config = {
                "P1": {"response_mins": 15, "resolution_mins": 120, "ola_mins": 60},
            }

        self.assertEqual(resolve_priority_targets(PolicyShortKeys(), "P1"), (15, 120, 60))
        # Missing tier falls back to policy's own tto_minutes / ttr_minutes instead of hardcoded 60/480
        self.assertEqual(resolve_priority_targets(PolicyShortKeys(), "P2"), (45, 300, 180))

        class PolicyLongKeys:
            tto_minutes = 30
            ttr_minutes = 240
            priorities_config = {
                "P2": {"response_minutes": 25, "resolution_minutes": 180, "ola_minutes": 90},
            }

        self.assertEqual(resolve_priority_targets(PolicyLongKeys(), "P2"), (25, 180, 90))
        self.assertEqual(resolve_priority_targets(PolicyLongKeys(), "P3"), (30, 240, 144))

    def test_evaluate_ticket_sla_uses_response_mins_and_policy_fallback(self):
        class ShortKeyPolicy:
            tto_minutes = 15
            ttr_minutes = 240
            priorities_config = {
                "P1": {"response_mins": 10, "resolution_mins": 90},
            }
            warning1_pct = 50.0
            warning2_pct = 75.0
            extend_to_eod = False

        class EmptyConfigPolicy:
            tto_minutes = 15
            ttr_minutes = 240
            priorities_config = {}
            warning1_pct = 50.0
            warning2_pct = 75.0
            extend_to_eod = False

        class MockTicket:
            priority_code = "P1"
            status = "ASSIGNED"
            opened_at = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
            sla_effective_start_at = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
            first_responded_at = None
            solved_at = None
            closed_at = None

        now_dt = datetime(2026, 6, 1, 9, 20, tzinfo=UTC)
        res_short = evaluate_ticket_sla(MockTicket(), ShortKeyPolicy(), self.standard_calendar, now_dt=now_dt)
        self.assertEqual(res_short["response"]["target_minutes"], 10)
        self.assertEqual(res_short["resolution"]["target_minutes"], 90)
        self.assertTrue(res_short["response"]["breached"])

        res_empty = evaluate_ticket_sla(MockTicket(), EmptyConfigPolicy(), self.standard_calendar, now_dt=now_dt)
        self.assertEqual(res_empty["response"]["target_minutes"], 15)
        self.assertEqual(res_empty["resolution"]["target_minutes"], 240)

    def test_calendar_schema_defaults_to_iso_weekdays_and_supports_holiday_dicts(self):
        from app.schemas_sla import WorkdayCalendarCreate

        cal = WorkdayCalendarCreate(name="Mon-Fri Default")
        self.assertEqual(cal.workdays, [1, 2, 3, 4, 5])

        dict_holiday_cal = {
            **self.standard_calendar,
            "holidays": [{"name": "Christmas", "date": "2026-12-25"}],
        }
        # 2026-12-25 is a Friday, skipped because it's a holiday dict
        self.assertEqual(get_day_working_segments("2026-12-25", 5, dict_holiday_cal), [])
        # Start Thu 2026-12-24 17:00 (30m left) + 60m -> skips Fri holiday + weekend -> Mon 2026-12-28 09:30
        due = add_working_minutes(datetime(2026, 12, 24, 17, 0, tzinfo=UTC), 60, dict_holiday_cal)
        self.assertEqual(due, datetime(2026, 12, 28, 9, 30, tzinfo=UTC))

    def test_resume_from_pending_does_not_double_add_wall_clock_delta(self):
        import asyncio
        from unittest.mock import AsyncMock, MagicMock, patch
        from app.models import Ticket, User
        from app.services.bulk_tickets import _apply_status

        pending_since = datetime(2026, 6, 5, 17, 0, tzinfo=UTC)
        original_tto = datetime(2026, 6, 8, 10, 0, tzinfo=UTC)
        original_ttr = datetime(2026, 6, 8, 17, 0, tzinfo=UTC)

        ticket = Ticket(
            id=42,
            entity_id=1,
            status="PENDING",
            assignee_id=2,
            tto_due_at=original_tto,
            ttr_due_at=original_ttr,
            custom_fields={"pending_since": pending_since.isoformat(), "paused_time_seconds": 0},
        )
        user = User(id=2, entity_id=1, email="tech@example.test", password_hash="x", name="Tech", profile_id=1)

        db = AsyncMock()
        db.scalar = AsyncMock(return_value=None)

        values = {"status": "ASSIGNED"}
        with patch("app.services.sla_service.handle_status_sla_transition", new=AsyncMock()) as mocked_transition:
            asyncio.run(_apply_status(db, ticket, user, values))
            mocked_transition.assert_awaited_once()

        # Deadlines must remain untouched by raw wall-clock pending_since math (handled exclusively by handle_status_sla_transition)
        self.assertEqual(ticket.tto_due_at, original_tto)
        self.assertEqual(ticket.ttr_due_at, original_ttr)
        self.assertGreaterEqual(values["custom_fields"]["paused_time_seconds"], 0)
        self.assertNotIn("pending_since", values["custom_fields"])

    def test_ticket_response_data_and_build_sla_state_report_met_and_remaining_minutes(self):
        from app.api.tickets import ticket_response_data
        from app.models import Profile, Ticket, User
        from app.services.sla_service import build_ticket_sla_state

        class MockPolicy:
            tto_minutes = 30
            ttr_minutes = 120
            priorities_config = {"P2": {"response_mins": 30, "resolution_mins": 120}}
            warning1_pct = 50.0
            warning2_pct = 75.0
            extend_to_eod = False

        solved_ticket = Ticket(
            id=99,
            title="Solved quickly",
            description="<p>Done</p>",
            type="INCIDENT",
            status="SOLVED",
            urgency=2,
            impact=2,
            priority=2,
            priority_code="P2",
            entity_id=1,
            source="web",
            requester_id=1,
            opened_at=datetime(2026, 6, 1, 9, 0, tzinfo=UTC),
            sla_effective_start_at=datetime(2026, 6, 1, 9, 0, tzinfo=UTC),
            first_responded_at=datetime(2026, 6, 1, 9, 10, tzinfo=UTC),
            solved_at=datetime(2026, 6, 1, 9, 45, tzinfo=UTC),
            tto_due_at=datetime(2026, 6, 1, 9, 30, tzinfo=UTC),
            ttr_due_at=datetime(2026, 6, 1, 11, 0, tzinfo=UTC),
            custom_fields={},
        )
        profile = Profile(id=1, name="Technician", interface="helpdesk", rights={"*": True})
        user = User(id=2, entity_id=1, email="tech@example.test", password_hash="x", name="Tech", profile_id=1)
        user.profile = profile

        eval_res = evaluate_ticket_sla(solved_ticket, MockPolicy(), self.standard_calendar, now_dt=datetime(2026, 6, 1, 10, 0, tzinfo=UTC))
        self.assertEqual(eval_res["health"], "met")
        sla_state = build_ticket_sla_state(solved_ticket, eval_res)
        self.assertEqual(sla_state["health"], "met")
        self.assertEqual(sla_state["resolution_target_minutes"], 120)

        payload = ticket_response_data(solved_ticket, user, eval_res)
        self.assertEqual(payload["sla_state"]["health"], "met")
        self.assertEqual(payload["sla_state"]["resolution_remaining_minutes"], 75.0)

        # Fallback path (without eval_res) should also report 'met' for closed tickets solved before deadline
        fallback_payload = ticket_response_data(solved_ticket, user)
        self.assertEqual(fallback_payload["sla_state"]["health"], "met")

    def test_check_sla_breaches_reads_percent_and_preserves_priority_code_on_escalation(self):
        import asyncio
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock, MagicMock, patch
        from app.models import SLA, Ticket
        from app.workers.tasks import _check_sla_breaches

        warn_ticket = Ticket(
            id=101,
            title="Approaching SLA warning",
            description="Test",
            status="ASSIGNED",
            priority=3,
            priority_code="P3",
            entity_id=1,
            requester_id=1,
            warn1_triggered=False,
            warn2_triggered=False,
            breach_triggered=False,
            response_breach_triggered=False,
        )
        breached_ticket = Ticket(
            id=102,
            title="Past SLA deadline",
            description="Test",
            status="ASSIGNED",
            priority=3,
            priority_code="P3",
            entity_id=1,
            requester_id=1,
            warn1_triggered=True,
            warn2_triggered=True,
            breach_triggered=False,
            response_breach_triggered=False,
            ttr_due_at=datetime(2026, 6, 1, 17, 0, tzinfo=UTC),
        )
        policy = SLA(id=1, name="Default", entity_id=1, auto_escalate_on_breach=True)

        fake_db = AsyncMock()
        fake_db.scalars = AsyncMock(return_value=[warn_ticket, breached_ticket])
        fake_db.add = MagicMock()
        fake_db.commit = AsyncMock()

        @asynccontextmanager
        async def fake_session_cm():
            yield fake_db

        async def fake_eval_live(ticket, _db):
            if ticket.id == 101:
                return {
                    "health": "warning_1",
                    "response": {"breached": False, "percent": 20.0},
                    "resolution": {"breached": False, "percent": 58.3},
                    "thresholds": {"warning1_pct": 50.0, "warning2_pct": 75.0},
                }
            return {
                "health": "breached",
                "response": {"breached": False, "percent": 40.0},
                "resolution": {"breached": True, "percent": 112.0},
                "thresholds": {"warning1_pct": 50.0, "warning2_pct": 75.0},
            }

        with (
            patch("app.workers.tasks.SessionLocal", fake_session_cm),
            patch("app.services.sla_service.evaluate_ticket_live", side_effect=fake_eval_live),
            patch("app.services.sla_service.get_ticket_policy_and_calendar", new=AsyncMock(return_value=(policy, None))),
            patch("app.workers.tasks.send_ticket_notification") as mock_notify,
        ):
            mock_notify.delay = MagicMock()
            asyncio.run(_check_sla_breaches())

        self.assertTrue(warn_ticket.warn1_triggered)
        self.assertTrue(breached_ticket.breach_triggered)
        # Queue priority escalates 3 -> 2, while baseline SLA target tier stays P3
        self.assertEqual(breached_ticket.priority, 2)
        self.assertEqual(breached_ticket.priority_code, "P3")
        audit_entries = [call.args[0] for call in fake_db.add.call_args_list]
        warn_audit = next(a for a in audit_entries if a.action == "sla_warning_50")
        self.assertEqual(warn_audit.diff["resolution_pct"], 58.3)

    def test_sla_analytics_excludes_paused_from_breached_and_counts_distinct_breaches(self):
        import asyncio
        from unittest.mock import AsyncMock, MagicMock, patch
        from app.api.sla import get_sla_analytics
        from app.models import Ticket, User

        paused_ticket = Ticket(id=1, entity_id=1, status="PENDING", breach_triggered=False, response_breach_triggered=False)
        resp_only_breach = Ticket(id=2, entity_id=1, status="ASSIGNED", breach_triggered=False, response_breach_triggered=True)
        closed_ticket = Ticket(id=3, entity_id=1, status="SOLVED", breach_triggered=False, response_breach_triggered=False)

        fake_db = AsyncMock()
        fake_db.scalars = AsyncMock(return_value=[paused_ticket, resp_only_breach, closed_ticket])
        user = User(id=1, entity_id=1, email="a@b.test", password_hash="x", name="A", profile_id=1)

        fake_evals = {
            1: {"is_on_hold": True, "is_closed": False, "response": {"breached": False}, "resolution": {"breached": False, "elapsed_minutes": 30.0}},
            2: {"is_on_hold": False, "is_closed": False, "response": {"breached": True}, "resolution": {"breached": False, "elapsed_minutes": 40.0}},
            3: {"is_on_hold": False, "is_closed": True, "response": {"breached": False}, "resolution": {"breached": False, "elapsed_minutes": 90.0}},
        }

        with patch("app.api.sla.evaluate_tickets_batch", new=AsyncMock(return_value=fake_evals)):
            result = asyncio.run(get_sla_analytics(user=user, db=fake_db))

        self.assertEqual(result["total_tickets"], 3)
        self.assertEqual(result["paused_count"], 1)
        self.assertEqual(result["breached_count"], 0)
        self.assertEqual(result["on_track_count"], 2)
        self.assertEqual(result["response_compliance_pct"], 66.7)
        self.assertEqual(result["resolution_compliance_pct"], 100.0)
        self.assertEqual(result["compliance_pct"], 66.7)
        self.assertEqual(result["avg_mttr_minutes"], 90.0)


if __name__ == "__main__":
    unittest.main()
