#!/usr/bin/env python
r"""
sisgym_cli.py — Conector desacoplado de consulta y modificación para el Agente Consultor de Hipertrofia.
Se conecta a la base de datos PostgreSQL de C:\sisgym utilizando el ORM y los servicios oficiales de Django,
sin modificar el código fuente de sisgym.
"""
import argparse
from datetime import date
from decimal import Decimal
import json
import os
from pathlib import Path
import subprocess
import sys

_DEFAULT_SISGYM = (
    r"C:\sisgym"
    if Path(r"C:\sisgym\manage.py").exists()
    else str(Path(__file__).resolve().parents[4] / "sisgym_orm")
)
SISGYM_PATH = Path(os.environ.get("SISGYM_PATH") or _DEFAULT_SISGYM)
BOT_DIR = Path(os.environ.get("BOT_DIR") or str(Path(__file__).resolve().parents[4] / "whatsapp_bot"))


def _parse_env_file(env_path: Path) -> dict:
    vals = {}
    if not env_path.exists():
        return vals
    for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


def _maybe_delegate_to_docker():
    """Si corre en Windows host, usa DATABASE_URL de la nube si está configurada; si no, delega a sisgym-web-1."""
    if os.environ.get("DATABASE_URL"):
        return
    bot_env = _parse_env_file(BOT_DIR / ".env")
    if bot_env.get("DATABASE_URL"):
        os.environ["DATABASE_URL"] = bot_env["DATABASE_URL"]
        return
    if os.environ.get("SISGYM_CLI_IN_CONTAINER") == "1" or Path("/.dockerenv").exists():
        return
    try:
        script_bytes = Path(__file__).read_bytes()
        cmd = ["docker", "exec", "-i", "-e", "SISGYM_CLI_IN_CONTAINER=1", "sisgym-web-1", "python", "-"]
        for arg in sys.argv[1:]:
            if arg.endswith(".json") and Path(arg).exists():
                os.environ["SISGYM_INLINE_SPEC"] = Path(arg).read_text(encoding="utf-8")
                cmd.insert(4, "-e")
                cmd.insert(5, f"SISGYM_INLINE_SPEC={os.environ['SISGYM_INLINE_SPEC']}")
            cmd.append(arg)
        proc = subprocess.run(cmd, input=script_bytes)
        sys.exit(proc.returncode)
    except FileNotFoundError:
        pass


def _bootstrap_django():
    _maybe_delegate_to_docker()
    app_dir = SISGYM_PATH
    if str(app_dir) not in sys.path:
        sys.path.insert(0, str(app_dir))
    env_vals = _parse_env_file(app_dir / ".env")
    for k, v in env_vals.items():
        os.environ.setdefault(k, v)
    os.environ.setdefault("DJANGO_SECRET_KEY", "consultant-agent-key")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django

    django.setup()


def _resolve_coach_and_athlete(athlete_id=None):
    from accounts.models import AthleteProfile, CoachProfile, User

    coach_profile = CoachProfile.objects.select_related("user").first()
    actor = coach_profile.user if coach_profile else User.objects.filter(is_active=True).first()
    if athlete_id:
        athlete = AthleteProfile.objects.select_related("user").get(pk=athlete_id)
    else:
        athlete = AthleteProfile.objects.select_related("user").first()
    return actor, coach_profile, athlete


def cmd_overview(_args):
    from accounts.models import AthleteProfile, CoachProfile
    from coaching.models import AthleteContext, AthleteGoal, WeeklyCoachReview
    from training.models import MacrocycleBlock, RoutineTemplate, TrainingPlan
    from wellness.models import DailyCheckIn, DiscomfortReport
    from workouts.models import WorkoutSession

    coaches = [
        {"id": str(c.pk), "email": c.user.email, "display_name": getattr(c, "display_name", str(c))}
        for c in CoachProfile.objects.select_related("user").all()
    ]
    athletes = []
    for a in AthleteProfile.objects.select_related("user").all():
        goals = [
            {
                "title": g.title,
                "goal_type": g.goal_type,
                "priority": g.priority,
                "status": g.status,
                "target_metric": g.target_metric,
            }
            for g in AthleteGoal.objects.filter(athlete=a, status="active")
        ]
        ctx = AthleteContext.objects.filter(athlete=a, valid_to__isnull=True).first()
        context_data = None
        if ctx:
            context_data = {
                "training_location": ctx.training_location,
                "target_sessions_per_week": ctx.target_sessions_per_week,
                "session_duration_minutes": ctx.session_duration_minutes,
                "preferences": ctx.preferences,
                "declared_limitations": ctx.declared_limitations,
                "available_days": [d.get_weekday_display() for d in ctx.available_days.all()],
                "equipment": [eq.equipment.name for eq in ctx.equipment_items.select_related("equipment").all()],
            }
        athletes.append(
            {
                "id": str(a.pk),
                "email": a.user.email,
                "name": a.user.get_full_name() or a.user.email,
                "active_goals": goals,
                "current_context": context_data,
                "workout_sessions_count": WorkoutSession.objects.filter(athlete=a, deleted_at__isnull=True).count(),
                "recent_checkins_count": DailyCheckIn.objects.filter(athlete=a).count(),
                "discomfort_reports_count": DiscomfortReport.objects.filter(athlete=a).count(),
                "weekly_reviews_count": WeeklyCoachReview.objects.filter(athlete=a).count(),
                "macrocycle_blocks": [
                    {
                        "id": str(b.pk),
                        "title": b.title,
                        "phase_type": b.phase_type,
                        "starts_on": b.starts_on.isoformat(),
                        "ends_on": b.ends_on.isoformat(),
                        "priority_focus": b.priority_focus,
                        "target_calories_kcal": b.target_calories_kcal,
                    }
                    for b in MacrocycleBlock.objects.filter(athlete=a, deleted_at__isnull=True)
                ],
            }
        )

    templates = [
        {
            "id": str(t.pk),
            "name": t.name,
            "objective": t.objective,
            "mesocycle_phase": t.mesocycle_phase,
            "target_days_per_week": t.target_days_per_week,
            "sessions_count": t.sessions.count(),
        }
        for t in RoutineTemplate.objects.filter(deleted_at__isnull=True)
    ]

    plans = []
    for p in TrainingPlan.objects.filter(deleted_at__isnull=True).select_related("athlete__user"):
        revs = [
            {
                "id": str(r.pk),
                "version": r.version,
                "status": r.status,
                "change_reason": r.change_reason,
                "sessions_count": r.sessions.filter(superseded_at__isnull=True).count(),
            }
            for r in p.revisions.all().order_by("-version")
        ]
        plans.append(
            {
                "id": str(p.pk),
                "name": p.name,
                "athlete": p.athlete.user.email,
                "objective": p.objective,
                "mesocycle_phase": p.mesocycle_phase,
                "progression_guidelines": p.progression_guidelines,
                "status": p.status,
                "starts_on": p.starts_on.isoformat() if p.starts_on else None,
                "ends_on": p.ends_on.isoformat() if p.ends_on else None,
                "revisions": revs,
            }
        )

    return {
        "coaches": coaches,
        "athletes": athletes,
        "templates": templates,
        "plans": plans,
    }


def _serialize_session_list(sessions_qs):
    from training.services import compute_muscle_volume_summary

    sessions = list(
        sessions_qs.prefetch_related(
            "exercises__sets",
            "exercises__exercise__primary_muscle_group",
            "exercises__exercise__equipment",
        ).order_by("position")
    )
    serialized_sessions = []
    for s in sessions:
        ex_list = []
        for ex_entry in s.exercises.all().order_by("position"):
            ex = ex_entry.exercise
            sets_list = [
                {
                    "position": st.position,
                    "set_type": st.set_type,
                    "target_reps_min": st.target_reps_min,
                    "target_reps_max": st.target_reps_max,
                    "target_load_kg": str(st.target_load_kg) if st.target_load_kg is not None else None,
                    "load_adjustment_pct": str(st.load_adjustment_pct) if st.load_adjustment_pct is not None else None,
                    "target_rir": st.target_rir,
                    "target_rpe": str(st.target_rpe) if st.target_rpe is not None else None,
                    "rest_seconds": st.rest_seconds,
                    "notes": st.notes,
                }
                for st in ex_entry.sets.all().order_by("position")
            ]
            ex_list.append(
                {
                    "entry_id": str(ex_entry.pk),
                    "position": ex_entry.position,
                    "exercise_id": str(ex.pk),
                    "exercise_name": ex.name,
                    "primary_muscle": ex.primary_muscle_group.name if ex.primary_muscle_group else None,
                    "movement_pattern": ex.movement_pattern,
                    "mechanic_type": ex.mechanic_type,
                    "block_label": ex_entry.block_label,
                    "target_tempo": ex_entry.target_tempo,
                    "technical_standard": ex_entry.technical_standard,
                    "progression_rule": ex_entry.progression_rule,
                    "instructions": ex_entry.instructions,
                    "sets": sets_list,
                }
            )
        serialized_sessions.append(
            {
                "session_id": str(s.pk),
                "position": s.position,
                "name": s.name,
                "scheduled_date": getattr(s, "scheduled_date", None).isoformat()
                if getattr(s, "scheduled_date", None)
                else None,
                "focus_note": s.focus_note,
                "estimated_duration_minutes": s.estimated_duration_minutes,
                "instructions": s.instructions,
                "edit_version": s.edit_version,
                "exercises": ex_list,
            }
        )
    volume_summary = compute_muscle_volume_summary(planned_sessions=sessions)
    return serialized_sessions, volume_summary


def cmd_plan_detail(args):
    from training.models import PlanRevision, TrainingPlan

    plan = TrainingPlan.objects.select_related("athlete__user").get(pk=args.plan_id)
    if args.revision_id:
        rev = PlanRevision.objects.get(pk=args.revision_id, plan=plan)
    else:
        rev = (
            plan.revisions.filter(status=PlanRevision.Status.DRAFT).order_by("-version").first()
            or plan.revisions.order_by("-version").first()
        )
    sessions_qs = rev.sessions.filter(superseded_at__isnull=True)
    sessions_data, volume_summary = _serialize_session_list(sessions_qs)
    return {
        "plan_id": str(plan.pk),
        "name": plan.name,
        "athlete": plan.athlete.user.email,
        "objective": plan.objective,
        "mesocycle_phase": plan.mesocycle_phase,
        "progression_guidelines": plan.progression_guidelines,
        "status": plan.status,
        "starts_on": plan.starts_on.isoformat() if plan.starts_on else None,
        "ends_on": plan.ends_on.isoformat() if plan.ends_on else None,
        "selected_revision": {
            "revision_id": str(rev.pk),
            "version": rev.version,
            "status": rev.status,
            "change_reason": rev.change_reason,
        },
        "muscle_volume_summary": volume_summary,
        "sessions": sessions_data,
    }


def cmd_template_detail(args):
    from training.models import RoutineTemplate

    tmpl = RoutineTemplate.objects.get(pk=args.template_id)
    sessions_data, volume_summary = _serialize_session_list(tmpl.sessions.all())
    return {
        "template_id": str(tmpl.pk),
        "name": tmpl.name,
        "description": tmpl.description,
        "objective": tmpl.objective,
        "mesocycle_phase": tmpl.mesocycle_phase,
        "progression_guidelines": tmpl.progression_guidelines,
        "target_days_per_week": tmpl.target_days_per_week,
        "muscle_volume_summary": volume_summary,
        "sessions": sessions_data,
    }


def cmd_workout_history(args):
    from wellness.models import DailyCheckIn, DiscomfortReport
    from workouts.models import WorkoutSession

    _, _, athlete = _resolve_coach_and_athlete(args.athlete_id)
    limit = args.limit or 15
    sessions = (
        WorkoutSession.objects.filter(athlete=athlete, deleted_at__isnull=True)
        .select_related("planned_session")
        .prefetch_related("exercises__actual_exercise__primary_muscle_group", "exercises__sets")
        .order_by("-started_at")[:limit]
    )
    workout_list = []
    for ws in sessions:
        ex_items = []
        for wex in ws.exercises.all().order_by("position"):
            sets_items = [
                {
                    "position": wset.position,
                    "set_type": wset.set_type,
                    "status": wset.status,
                    "actual_reps": wset.actual_reps,
                    "actual_load_kg": str(wset.actual_load_kg) if wset.actual_load_kg is not None else None,
                    "actual_rir": wset.actual_rir,
                    "actual_rpe": str(wset.actual_rpe) if wset.actual_rpe is not None else None,
                    "technique_quality": wset.technique_quality,
                    "rest_seconds_recorded": wset.rest_seconds_recorded,
                    "notes": wset.notes,
                }
                for wset in wex.sets.all().order_by("position")
            ]
            ex_items.append(
                {
                    "position": wex.position,
                    "exercise_name": wex.actual_exercise.name,
                    "primary_muscle": wex.actual_exercise.primary_muscle_group.name
                    if wex.actual_exercise.primary_muscle_group
                    else None,
                    "status": wex.status,
                    "machine_setting_notes": wex.machine_setting_notes,
                    "substitution_reason": wex.substitution_reason,
                    "notes": wex.notes,
                    "sets": sets_items,
                }
            )
        workout_list.append(
            {
                "workout_id": str(ws.pk),
                "title": ws.display_title,
                "status": ws.status,
                "started_at": ws.started_at.isoformat(),
                "ended_at": ws.ended_at.isoformat() if ws.ended_at else None,
                "session_rpe": str(ws.session_rpe) if ws.session_rpe is not None else None,
                "pre_workout_readiness": ws.pre_workout_readiness,
                "pump_sensation": ws.pump_sensation,
                "joint_comfort": ws.joint_comfort,
                "bodyweight_kg": str(ws.bodyweight_kg) if ws.bodyweight_kg is not None else None,
                "notes": ws.notes,
                "exercises": ex_items,
            }
        )

    checkins = [
        {
            "date": c.date.isoformat(),
            "sleep_hours": str(c.sleep_hours) if c.sleep_hours is not None else None,
            "sleep_quality": c.sleep_quality,
            "energy_level": c.energy_level,
            "stress_level": c.stress_level,
            "motivation_level": c.motivation_level,
            "steps_count": c.steps_count,
            "cardio_minutes": c.cardio_minutes,
            "notes": c.notes,
        }
        for c in DailyCheckIn.objects.filter(athlete=athlete).order_by("-date")[:limit]
    ]

    discomforts = [
        {
            "reported_at": d.reported_at.isoformat(),
            "body_area": d.body_area,
            "body_area_display": d.get_body_area_display(),
            "side": d.side,
            "intensity": d.intensity,
            "description": d.description,
        }
        for d in DiscomfortReport.objects.filter(athlete=athlete).order_by("-reported_at")[:limit]
    ]

    return {
        "athlete": athlete.user.email,
        "workout_sessions": workout_list,
        "recent_checkins": checkins,
        "discomfort_reports": discomforts,
    }


def cmd_search_exercises(args):
    from django.db.models import Q
    from exercises.models import Exercise

    qs = Exercise.objects.filter(is_active=True).select_related("primary_muscle_group").prefetch_related("equipment")
    if args.query:
        for token in args.query.strip().split():
            qs = qs.filter(
                Q(name__icontains=token)
                | Q(primary_muscle_group__name__icontains=token)
                | Q(primary_muscle_group__code__icontains=token)
                | Q(description__icontains=token)
            )
    if args.muscle:
        qs = qs.filter(
            Q(primary_muscle_group__name__icontains=args.muscle)
            | Q(primary_muscle_group__code__icontains=args.muscle)
        )
    if args.pattern:
        qs = qs.filter(movement_pattern=args.pattern)
    if args.mechanic:
        qs = qs.filter(mechanic_type=args.mechanic)
    if args.equipment:
        qs = qs.filter(
            Q(equipment__name__icontains=args.equipment)
            | Q(equipment__code__icontains=args.equipment)
            | Q(equipment__category__icontains=args.equipment)
        ).distinct()

    limit = args.limit or 25
    results = []
    for ex in qs.order_by("name")[:limit]:
        results.append(
            {
                "id": str(ex.pk),
                "name": ex.name,
                "primary_muscle": ex.primary_muscle_group.name if ex.primary_muscle_group else None,
                "primary_muscle_code": ex.primary_muscle_group.code if ex.primary_muscle_group else None,
                "movement_pattern": ex.movement_pattern,
                "mechanic_type": ex.mechanic_type,
                "tracking_type": ex.tracking_type,
                "load_type": ex.load_type,
                "equipment": [eq.name for eq in ex.equipment.all()],
                "recommended_tempo": ex.recommended_tempo,
                "coaching_cues": ex.coaching_cues,
            }
        )
    return {"count": len(results), "exercises": results}


def cmd_create_draft_revision(args):
    from training.models import PlanRevision, TrainingPlan
    from training.services import create_new_plan_revision

    actor, _, _ = _resolve_coach_and_athlete()
    plan = TrainingPlan.objects.get(pk=args.plan_id)
    existing_draft = plan.revisions.filter(status=PlanRevision.Status.DRAFT).first()
    if existing_draft:
        return {
            "status": "already_exists",
            "revision_id": str(existing_draft.pk),
            "version": existing_draft.version,
            "change_reason": existing_draft.change_reason,
        }
    rev = create_new_plan_revision(
        actor=actor,
        plan=plan,
        change_reason=args.reason or "Ajuste del Consultor IA (Consejo Hipertrofia)",
        clone_pending_from_latest=not args.blank,
    )
    return {
        "status": "created",
        "revision_id": str(rev.pk),
        "version": rev.version,
        "change_reason": rev.change_reason,
        "sessions_count": rev.sessions.count(),
    }


def cmd_publish_revision(args):
    from training.models import PlanRevision
    from training.services import publish_plan_revision

    actor, _, _ = _resolve_coach_and_athlete()
    rev = PlanRevision.objects.get(pk=args.revision_id)
    published = publish_plan_revision(actor=actor, revision=rev)
    return {
        "status": "published",
        "revision_id": str(published.pk),
        "version": published.version,
        "published_at": published.published_at.isoformat() if published.published_at else None,
    }


def _build_sets_from_spec(exercise, item_spec):
    from training.services import build_ibon_suberbiola_sets, build_linear_sets

    if "sets" in item_spec and isinstance(item_spec["sets"], list) and item_spec["sets"]:
        return item_spec["sets"]

    mode = (item_spec.get("prescription_mode") or "ibon").lower()
    if mode in ("ibon", "top_backoff", "suberbiola"):
        top_load = Decimal(str(item_spec["top_load_kg"])) if item_spec.get("top_load_kg") is not None else None
        drop_pct = Decimal(str(item_spec.get("backoff_drop_pct", "-12.50")))
        return build_ibon_suberbiola_sets(
            exercise=exercise,
            warmup_sets=int(item_spec.get("warmup_sets", 2)),
            top_reps_min=int(item_spec.get("top_reps_min", 6)),
            top_reps_max=int(item_spec.get("top_reps_max", 8)),
            top_load_kg=top_load,
            top_rir=int(item_spec.get("top_rir", 1)),
            top_rest_seconds=int(item_spec.get("top_rest_seconds", 210)),
            backoff_count=int(item_spec.get("backoff_count", 2)),
            backoff_reps_min=int(item_spec.get("backoff_reps_min", 9)),
            backoff_reps_max=int(item_spec.get("backoff_reps_max", 12)),
            backoff_drop_pct=drop_pct,
            backoff_rir=int(item_spec.get("backoff_rir", 1)),
            backoff_rest_seconds=int(item_spec.get("backoff_rest_seconds", 150)),
        )
    else:
        load_kg = Decimal(str(item_spec["load_kg"])) if item_spec.get("load_kg") is not None else None
        return build_linear_sets(
            exercise=exercise,
            working_sets=int(item_spec.get("working_sets", 3)),
            warmup_sets=int(item_spec.get("warmup_sets", 0)),
            reps_min=int(item_spec.get("reps_min", 10)),
            reps_max=int(item_spec.get("reps_max", 14)),
            load_kg=load_kg,
            rir=int(item_spec.get("rir", 1)),
            rest_seconds=int(item_spec.get("rest_seconds", 120)),
        )


def cmd_apply_spec(args):
    """
    Aplica una especificación JSON para crear o actualizar una plantilla, un plan, o una sesión
    utilizando los servicios transaccionales de sisgym.
    """
    from exercises.models import Exercise
    from training.models import PlannedSession, PlanRevision, RoutineTemplate, TemplateSession, TrainingPlan
    from training.services import (
        add_session_to_revision,
        add_session_to_template,
        create_blank_plan,
        create_new_plan_revision,
        create_routine_template,
        publish_plan_revision,
        save_planned_session_bundle,
        save_template_session_bundle,
    )

    inline_spec = os.environ.get("SISGYM_INLINE_SPEC")
    if inline_spec:
        spec = json.loads(inline_spec)
    else:
        spec_path = Path(args.spec_file)
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
    actor, _, athlete = _resolve_coach_and_athlete(spec.get("athlete_id"))
    action = spec.get("action")

    if action == "update_planned_session":
        sess = PlannedSession.objects.get(pk=spec["session_id"])
        exercises_bundle = []
        for ex_item in spec["exercises"]:
            ex_obj = Exercise.objects.get(pk=ex_item["exercise_id"])
            sets_data = _build_sets_from_spec(ex_obj, ex_item)
            exercises_bundle.append(
                {
                    "entry_id": ex_item.get("entry_id"),
                    "exercise_id": str(ex_obj.pk),
                    "block_label": ex_item.get("block_label", ""),
                    "target_tempo": ex_item.get("target_tempo", ex_obj.recommended_tempo or "2-1-1-0"),
                    "technical_standard": ex_item.get("technical_standard", ""),
                    "progression_rule": ex_item.get("progression_rule", ""),
                    "instructions": ex_item.get("instructions", ""),
                    "sets": sets_data,
                }
            )
        bundle = {
            "session_meta": spec.get("session_meta", {}),
            "exercises": exercises_bundle,
        }
        res = save_planned_session_bundle(actor=actor, planned_session=sess, bundle_data=bundle)
        return {
            "status": "updated_planned_session",
            "session_id": str(res["session"].pk),
            "edit_version": res["edit_version"],
            "exercises_count": len(res["exercises"]),
        }

    elif action == "update_template_session":
        sess = TemplateSession.objects.get(pk=spec["session_id"])
        exercises_bundle = []
        for ex_item in spec["exercises"]:
            ex_obj = Exercise.objects.get(pk=ex_item["exercise_id"])
            sets_data = _build_sets_from_spec(ex_obj, ex_item)
            exercises_bundle.append(
                {
                    "entry_id": ex_item.get("entry_id"),
                    "exercise_id": str(ex_obj.pk),
                    "block_label": ex_item.get("block_label", ""),
                    "target_tempo": ex_item.get("target_tempo", ex_obj.recommended_tempo or "2-1-1-0"),
                    "technical_standard": ex_item.get("technical_standard", ""),
                    "progression_rule": ex_item.get("progression_rule", ""),
                    "instructions": ex_item.get("instructions", ""),
                    "sets": sets_data,
                }
            )
        bundle = {
            "session_meta": spec.get("session_meta", {}),
            "exercises": exercises_bundle,
        }
        res = save_template_session_bundle(actor=actor, template_session=sess, bundle_data=bundle)
        return {
            "status": "updated_template_session",
            "session_id": str(res["session"].pk),
            "edit_version": res["edit_version"],
            "exercises_count": len(res["exercises"]),
        }

    elif action == "create_or_update_plan":
        if spec.get("plan_id"):
            plan = TrainingPlan.objects.get(pk=spec["plan_id"])
            if spec.get("name"):
                plan.name = spec["name"]
            if spec.get("objective"):
                plan.objective = spec["objective"]
            if spec.get("mesocycle_phase"):
                plan.mesocycle_phase = spec["mesocycle_phase"]
            if spec.get("progression_guidelines"):
                plan.progression_guidelines = spec["progression_guidelines"]
            plan.save()
            rev = plan.revisions.filter(status=PlanRevision.Status.DRAFT).first()
            if not rev:
                rev = create_new_plan_revision(
                    actor=actor,
                    plan=plan,
                    change_reason=spec.get("change_reason", "Revisión por Consultor IA"),
                    clone_pending_from_latest=bool(spec.get("clone_pending", False)),
                )
        else:
            plan, rev = create_blank_plan(
                actor=actor,
                athlete_profile=athlete,
                data={
                    "name": spec["name"],
                    "objective": spec.get("objective", ""),
                    "mesocycle_phase": spec.get("mesocycle_phase", "intensification"),
                    "progression_guidelines": spec.get("progression_guidelines", ""),
                    "starts_on": date.fromisoformat(spec["starts_on"]) if spec.get("starts_on") else None,
                    "ends_on": date.fromisoformat(spec["ends_on"]) if spec.get("ends_on") else None,
                },
            )

        created_sessions = []
        for s_spec in spec.get("sessions", []):
            if s_spec.get("session_id"):
                psess = PlannedSession.objects.get(pk=s_spec["session_id"], plan_revision=rev)
            else:
                psess = add_session_to_revision(
                    actor=actor,
                    revision=rev,
                    data={
                        "name": s_spec["name"],
                        "scheduled_date": date.fromisoformat(s_spec["scheduled_date"])
                        if s_spec.get("scheduled_date")
                        else None,
                        "focus_note": s_spec.get("focus_note", ""),
                        "estimated_duration_minutes": s_spec.get("estimated_duration_minutes", 75),
                        "instructions": s_spec.get("instructions", ""),
                    },
                )
            exercises_bundle = []
            for ex_item in s_spec.get("exercises", []):
                ex_obj = Exercise.objects.get(pk=ex_item["exercise_id"])
                sets_data = _build_sets_from_spec(ex_obj, ex_item)
                exercises_bundle.append(
                    {
                        "exercise_id": str(ex_obj.pk),
                        "block_label": ex_item.get("block_label", ""),
                        "target_tempo": ex_item.get("target_tempo", ex_obj.recommended_tempo or "2-1-1-0"),
                        "technical_standard": ex_item.get("technical_standard", ""),
                        "progression_rule": ex_item.get("progression_rule", ""),
                        "instructions": ex_item.get("instructions", ""),
                        "sets": sets_data,
                    }
                )
            if exercises_bundle:
                save_planned_session_bundle(
                    actor=actor,
                    planned_session=psess,
                    bundle_data={
                        "session_meta": {
                            "name": s_spec["name"],
                            "focus_note": s_spec.get("focus_note", ""),
                            "estimated_duration_minutes": s_spec.get("estimated_duration_minutes", 75),
                            "instructions": s_spec.get("instructions", ""),
                            "scheduled_date": s_spec.get("scheduled_date"),
                        },
                        "exercises": exercises_bundle,
                    },
                )
            created_sessions.append({"session_id": str(psess.pk), "name": psess.name})

        if spec.get("publish", False):
            publish_plan_revision(actor=actor, revision=rev)

        return {
            "status": "plan_ready",
            "plan_id": str(plan.pk),
            "plan_name": plan.name,
            "revision_id": str(rev.pk),
            "revision_version": rev.version,
            "revision_status": rev.status,
            "sessions": created_sessions,
        }

    elif action == "create_template":
        tmpl = create_routine_template(
            actor=actor,
            data={
                "name": spec["name"],
                "description": spec.get("description", ""),
                "objective": spec.get("objective", ""),
                "mesocycle_phase": spec.get("mesocycle_phase", "intensification"),
                "progression_guidelines": spec.get("progression_guidelines", ""),
                "target_days_per_week": spec.get("target_days_per_week"),
            },
        )
        created_sessions = []
        for s_spec in spec.get("sessions", []):
            tsess = add_session_to_template(
                actor=actor,
                template=tmpl,
                data={
                    "name": s_spec["name"],
                    "focus_note": s_spec.get("focus_note", ""),
                    "estimated_duration_minutes": s_spec.get("estimated_duration_minutes", 75),
                    "instructions": s_spec.get("instructions", ""),
                },
            )
            exercises_bundle = []
            for ex_item in s_spec.get("exercises", []):
                ex_obj = Exercise.objects.get(pk=ex_item["exercise_id"])
                sets_data = _build_sets_from_spec(ex_obj, ex_item)
                exercises_bundle.append(
                    {
                        "exercise_id": str(ex_obj.pk),
                        "block_label": ex_item.get("block_label", ""),
                        "target_tempo": ex_item.get("target_tempo", ex_obj.recommended_tempo or "2-1-1-0"),
                        "technical_standard": ex_item.get("technical_standard", ""),
                        "progression_rule": ex_item.get("progression_rule", ""),
                        "instructions": ex_item.get("instructions", ""),
                        "sets": sets_data,
                    }
                )
            if exercises_bundle:
                save_template_session_bundle(
                    actor=actor,
                    template_session=tsess,
                    bundle_data={"exercises": exercises_bundle},
                )
            created_sessions.append({"session_id": str(tsess.pk), "name": tsess.name})
        return {
            "status": "template_created",
            "template_id": str(tmpl.pk),
            "name": tmpl.name,
            "sessions": created_sessions,
        }

    elif action == "record_coach_review":
        from coaching.models import CoachObservation, WeeklyCoachReview

        if spec.get("week_start"):
            wk = date.fromisoformat(spec["week_start"])
            review, _ = WeeklyCoachReview.objects.update_or_create(
                athlete=athlete,
                week_start=wk,
                defaults={
                    "author": actor,
                    "decision_notes": spec["decision_notes"],
                    "calorie_adjustment_kcal": spec.get("calorie_adjustment_kcal"),
                    "cardio_target_minutes": spec.get("cardio_target_minutes"),
                },
            )
            return {"status": "weekly_review_saved", "review_id": str(review.pk), "week_start": wk.isoformat()}
        else:
            obs = CoachObservation.objects.create(
                athlete=athlete,
                author=actor,
                category=spec.get("category", "training"),
                title=spec["title"],
                text=spec["text"],
            )
            return {"status": "observation_saved", "observation_id": str(obs.pk), "title": obs.title}

    raise ValueError(f"Acción no reconocida en spec: {action}")


def main():
    parser = argparse.ArgumentParser(description="Conector CLI del Consultor de Hipertrofia para sisgym")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("overview", help="Resumen de entrenadores, atletas, plantillas y planes en sisgym")

    p_plan = sub.add_parser("plan-detail", help="Detalle completo de un plan y su volumen por músculo")
    p_plan.add_argument("--plan-id", required=True)
    p_plan.add_argument("--revision-id", default=None)

    p_tmpl = sub.add_parser("template-detail", help="Detalle completo de una plantilla y su volumen por músculo")
    p_tmpl.add_argument("--template-id", required=True)

    p_hist = sub.add_parser("workout-history", help="Historial de entrenamientos, check-ins y molestias del atleta")
    p_hist.add_argument("--athlete-id", default=None)
    p_hist.add_argument("--limit", type=int, default=15)

    p_ex = sub.add_parser("search-exercises", help="Buscar ejercicios en el catálogo biomecánico de sisgym")
    p_ex.add_argument("--query", default="")
    p_ex.add_argument("--muscle", default="")
    p_ex.add_argument("--pattern", default="")
    p_ex.add_argument("--mechanic", default="")
    p_ex.add_argument("--equipment", default="")
    p_ex.add_argument("--limit", type=int, default=25)

    p_draft = sub.add_parser("create-draft-revision", help="Crear revisión en borrador para un plan activo")
    p_draft.add_argument("--plan-id", required=True)
    p_draft.add_argument("--reason", default="")
    p_draft.add_argument("--blank", action="store_true")

    p_pub = sub.add_parser("publish-revision", help="Publicar una revisión en borrador")
    p_pub.add_argument("--revision-id", required=True)

    p_apply = sub.add_parser("apply-spec", help="Aplicar un archivo JSON de creación/modificación en sisgym")
    p_apply.add_argument("--spec-file", required=True)

    args = parser.parse_args()
    _bootstrap_django()

    dispatch = {
        "overview": cmd_overview,
        "plan-detail": cmd_plan_detail,
        "template-detail": cmd_template_detail,
        "workout-history": cmd_workout_history,
        "search-exercises": cmd_search_exercises,
        "create-draft-revision": cmd_create_draft_revision,
        "publish-revision": cmd_publish_revision,
        "apply-spec": cmd_apply_spec,
    }
    result = dispatch[args.cmd](args)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
