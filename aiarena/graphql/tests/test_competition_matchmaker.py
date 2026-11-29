from aiarena.core.models import Competition
from aiarena.core.tests.base import GraphQLTest
from aiarena.graphql import CompetitionType


class TestCompetitionMatchmaker(GraphQLTest):
    # language=graphql
    matchmaker_query = """
        query ($id: ID!) {
            node(id: $id) {
                ... on CompetitionType {
                    matchmaker
                }
            }
        }
    """

    def _matchmaker(self, competition):
        variables = {"id": self.to_global_id(CompetitionType, competition.id)}
        return self.query(self.matchmaker_query, variables=variables)["node"]["matchmaker"]

    def test_the_matchmaker_has_the_values_the_competition_page_compares_with(self, competition):
        assert self._matchmaker(competition) == "ROUND_ROBIN"

        competition.matchmaker = Competition.Matchmaker.STOCHASTIC
        competition.save()

        assert self._matchmaker(competition) == "STOCHASTIC"
