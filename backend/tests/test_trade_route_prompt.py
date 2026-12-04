"""机制 12：商路状态必须进入财政与外务事实边界。"""
from app.agents.seat_prompt_renderer import render_seat_prompt
from app.domain.civ import TradeRoute, pair_key
from app.domain.court import CourtSeat
from app.domain.enums import RouteStatus
from tests._court_baseline_fixture import baseline_country_id, build_world, seat_view


def test_trade_route_is_visible_to_finance_and_foreign_only():
    world = build_world("sim-d220-trade-prompt")
    world.ruleset_id = "classical"
    country_id = baseline_country_id(world)
    partner_id = next(cid for cid in sorted(world.countries) if cid != country_id)
    blocker_id = next(cid for cid in sorted(world.countries)
                      if cid not in {country_id, partner_id})
    world.trade_routes = [TradeRoute(
        route_id="route-d220", pair_key=pair_key(country_id, partner_id),
        path_cell_keys=["0,0", "1,0", "2,0"],
        status=RouteStatus.BLOCKADED, base_value=100.0,
        blocked_by=[blocker_id],
    )]
    prompts = {seat: render_seat_prompt(seat_view(world, seat, country_id))[1]
               for seat in (CourtSeat.FINANCE_MINISTER,
                             CourtSeat.FOREIGN_MINISTER,
                             CourtSeat.WAR_MINISTER,
                             CourtSeat.INTERIOR_MINISTER)}
    for seat in (CourtSeat.FINANCE_MINISTER, CourtSeat.FOREIGN_MINISTER):
        assert "route-d220" in prompts[seat]
        assert f"伙伴 {partner_id}" in prompts[seat]
        assert "状态 BLOCKADED" in prompts[seat]
        assert f"封锁者 {blocker_id}" in prompts[seat]
    assert "基准价值 100" in prompts[CourtSeat.FINANCE_MINISTER]
    assert "基准价值" not in prompts[CourtSeat.FOREIGN_MINISTER]
    assert "route-d220" not in prompts[CourtSeat.WAR_MINISTER]
    assert "route-d220" not in prompts[CourtSeat.INTERIOR_MINISTER]
