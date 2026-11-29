from django.utils import timezone

from aiarena.core.exceptions import CompetitionClosing, CompetitionPaused
from aiarena.core.models import Competition, CompetitionParticipation, Match, Round

from .divisions import update_divisions


def open_round(competition: Competition, matchmaker: str = Competition.Matchmaker.ROUND_ROBIN) -> Round:
    """
    Open the competition's next round for `matchmaker`, updating divisions if it starts a new cycle.

    A stochastic round is a period that accepts new matches until it is sealed; a round-robin round
    is sealed from the start, as its whole schedule is created with it. Either way, the competition's
    open period, if any, is sealed first.
    """
    if competition.is_paused:
        raise CompetitionPaused()
    if competition.is_closing:  # we should technically never hit this
        raise CompetitionClosing()

    # Before changing the competition: sealing may complete a round, which refreshes the
    # competition from the database.
    seal_open_rounds(competition)

    new_round = Round.objects.create(
        competition=competition,
        matchmaker=matchmaker,
        accepts_new_matches=matchmaker == Competition.Matchmaker.STOCHASTIC,
    )
    if competition.rounds_this_cycle >= competition.rounds_per_cycle:
        competition.rounds_this_cycle = 1
    else:
        competition.rounds_this_cycle += 1

    if competition.rounds_this_cycle == 1:
        update_divisions(competition, new_round)
    # Only what opening a round changes: saving the rest would undo an admin's edit made meanwhile,
    # such as pausing the competition or switching its matchmaker.
    competition.save(update_fields=["rounds_this_cycle", "n_divisions"])

    placed_participants = CompetitionParticipation.objects.only("id").filter(
        competition=competition, active=True, division_num__gte=CompetitionParticipation.MIN_DIVISION
    )
    # Pre-list the IDs to get around this while on mariadb: https://code.djangoproject.com/ticket/28787
    p_ids = [p.id for p in placed_participants]
    CompetitionParticipation.objects.filter(competition=competition).exclude(id__in=p_ids).update(
        participated_in_most_recent_round=False
    )
    placed_participants.update(participated_in_most_recent_round=True)

    return new_round


def seal_open_rounds(competition: Competition):
    """
    Stop adding matches to the competition's open period, and complete it if all its matches have a result.

    The caller holds the competition's matchmaking lock, so no request is adding a match meanwhile.
    """
    for round in Round.objects.filter(competition=competition, accepts_new_matches=True):
        # Completing the round may close the competition; let that update the caller's instance.
        round.competition = competition
        round.accepts_new_matches = False
        round.save(update_fields=["accepts_new_matches"])
        # A result being submitted right now holds its match's row until it commits, and it checked
        # for completion without seeing the round sealed. Wait for it, so that the check below sees
        # its result; otherwise neither would complete the round. Matches still without a result
        # stay locked until this transaction ends, so their results will see the round sealed.
        list(Match.objects.select_for_update().filter(round=round, result=None).values_list("id", flat=True))
        update_round_if_completed(round)


def reopen_period(period: Round):
    """
    Let a sealed period take matches again, completed or not.

    For a competition that leaves stochastic and returns within a day: the day keeps its one period
    rather than gaining a second, which would count as another round of the cycle.
    """
    period.accepts_new_matches = True
    period.complete = False
    period.finished = None
    period.save(update_fields=["accepts_new_matches", "complete", "finished"])


def update_round_if_completed(round: Round):
    """
    If the round is sealed and all its matches have been run, mark it as complete
    """
    # Read afresh: the caller's copy may be from before the round was sealed.
    round.refresh_from_db(fields=["accepts_new_matches", "complete", "finished"])
    if round.complete:
        # Nothing should call this method on an already completed round. Highlight the bug.
        raise ValueError(f"Round {round.id} is already complete")

    # An open period gets more matches; otherwise it would complete whenever its running matches ran out.
    if round.accepts_new_matches or _not_all_matches_have_a_result(round):
        return

    # Only if it is still sealed: the period may have been reopened since the check above.
    finished = timezone.now()
    completed = Round.objects.filter(id=round.id, accepts_new_matches=False, complete=False).update(
        complete=True, finished=finished
    )
    if not completed:
        return
    round.complete, round.finished = True, finished

    # After completing the round, try to close the competition
    round.competition.try_to_close()


def _not_all_matches_have_a_result(round: Round) -> bool:
    """
    Check whether there are any matches in the round that still lack a result.
    """
    return round.match_set.filter(result=None).exists()
