"""Human practice module: learn secure coding by completing defective code.

    from evivibe.practice import challenges, engine, storage
    ch = challenges.by_id("E02-sql-param")
    attempt = engine.grade(ch, learner_code)
"""

from . import challenges, engine, models, storage
from .models import Attempt, Challenge, Progress

__all__ = ["challenges", "engine", "models", "storage",
           "Attempt", "Challenge", "Progress"]
