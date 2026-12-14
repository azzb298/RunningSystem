"""Stage/capability decision for assistant features (pure helper)."""


def capabilities(config) -> dict:
    legacy = config.release_stage == "legacy"
    generation = (
        config.release_stage != "free_run" and bool(config.plan_generation_enabled)
    )
    from app.plan_generation import real_llm_configured

    if generation and config.app_env == "production":
        # Production enabling requires a real HTTPS model endpoint + creds,
        # independent of the legacy release flag.
        generation = real_llm_configured(config)
    return {
        "release_stage": config.release_stage,
        "run_modes": ["free", "custom", "campus"]
        if config.release_stage != "free_run"
        else ["free"],
        "features": {
            "plans": config.release_stage != "free_run",
            "personal_plans": config.release_stage == "core",
            "assistant": legacy,
            "fortune": legacy,
            "daily_fortune": config.release_stage == "core",
            "pet": config.pet_enabled,
            "plan_generation": generation,
            "run_feedback": generation,
            "school_header": False,
            "manual_review": False,
            "monthly_history": True,
            "background_recording": False,
        },
        "history_timezone": "Asia/Shanghai",
        "history_date_basis": "started_at",
    }
