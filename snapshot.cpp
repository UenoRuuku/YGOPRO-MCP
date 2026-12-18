// Narrow snapshot API for the referee. No stable card identifiers or deck slots.
#include "duel.h"
#include "field.h"
#include "card.h"
#include "effect.h"
#include "ocgapi.h"

extern "C" __declspec(dllexport) void table_info(intptr_t handle, int32_t* out) {
    auto& f = *reinterpret_cast<duel*>(handle)->game_field;
    out[0] = f.infos.turn_id;
    out[1] = f.infos.turn_player;
    out[2] = f.infos.phase;
    out[3] = f.player[0].lp;
    out[4] = f.player[1].lp;
    out[5] = static_cast<int32_t>(f.core.current_chain.size());
}

extern "C" __declspec(dllexport) int visible_cards(intptr_t handle, int viewer, int side,
        int zone, int32_t* out, int capacity) {
    auto& p = reinterpret_cast<duel*>(handle)->game_field->player[side];
    const card_vector* cards;
    switch (zone) {
        case LOCATION_HAND: if (side != viewer) return 0; cards = &p.list_hand; break;
        case LOCATION_MZONE: cards = &p.list_mzone; break;
        case LOCATION_SZONE: cards = &p.list_szone; break;
        case LOCATION_GRAVE: cards = &p.list_grave; break;
        case LOCATION_REMOVED: cards = &p.list_remove; break;
        case LOCATION_EXTRA: cards = &p.list_extra; break;
        default: return 0;
    }
    int n = 0;
    for (auto* c : *cards) {
        if (!c) continue;
        bool faceup = (c->current.position & POS_FACEUP) != 0;
        if (zone == LOCATION_EXTRA && side != viewer && !faceup) continue;
        if (n >= capacity) return -1;
        bool known = side == viewer || faceup || zone == LOCATION_GRAVE;
        auto row = out + 5 * n++;
        row[0] = zone == LOCATION_EXTRA ? -1 : c->current.sequence;
        row[1] = known ? c->data.code : 0;
        row[2] = c->current.position;
        if (faceup && zone == LOCATION_MZONE) {
            row[3] = c->get_attack();
            row[4] = c->get_defense();
        }
    }
    return n;
}
