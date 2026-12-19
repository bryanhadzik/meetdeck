"""Server-side helpers for the spectator meet board (/web/meetboard).

The board has two panels: the heat in the water (live CTS data) and the heat
that swims next (from the loaded start lists alone, so it keeps working if the
console link drops).
"""

import re

# Meet board looks, chosen on the Team Colors page (or ?style= per TV)
BOARD_STYLES = {
    'classic': 'Classic - dark board, team color stripe beside each lane',
    'lanes':   'Lanes - each lane filled with its team color',
    'pool':    'Pool - blue water with lane ropes, team chips',
    'light':   'Light - white board for bright rooms, team chips',
}

# Region 11 (UHSAA 2025-27) plus Grantsville. Board tints, not raw school
# colors: each is lifted to clear 3:1 against the #0b1618 board background.
# Every hex is an approximation - override them on the Team Colors page.
DEFAULT_TEAM_COLORS = {
    'TOOEL': {'name': 'Tooele',         'color': '#9B5DE5', 'alt': '#E8EEEE', 'aliases': ['TOOE']},
    'STAN':  {'name': 'Stansbury',      'color': '#3D7FF0', 'alt': '#A8B2B8', 'aliases': ['SHS']},  # black, royal blue, silver
    'GHS':   {'name': 'Grantsville',    'color': '#E5383B', 'alt': '#E8EEEE'},
    'DPEAK': {'name': 'Deseret Peak',   'color': '#C9B45C', 'alt': '#8E9AA3', 'aliases': ['DPHS']},  # Vegas gold, black
    'BRHS':  {'name': 'Bear River',     'color': '#E8EEEE', 'alt': '#9AA6AB'},
    'SVHS':  {'name': 'Sky View',       'color': '#3E9BD6', 'alt': '#FFD24D'},
    'MCHS':  {'name': 'Mountain Crest', 'color': '#FF8C42', 'alt': '#5B8FE8'},
    'RIDGE': {'name': 'Ridgeline',      'color': '#7ACC3E', 'alt': '#A5ACAF', 'aliases': ['RIDG']},
    'GCHS':  {'name': 'Green Canyon',   'color': '#3FB58A', 'alt': '#BFC7CA'},
    # Timpanogos is THS in the state Team Manager list (utahswimcoach.com); TIMP is Timpview
    'THS':   {'name': 'Timpanogos',     'color': '#3F7FD9', 'alt': '#3FAE6A', 'aliases': ['TIMPA']},  # navy (lifted), green, grey
    # Meet Manager codes for the Mel Roberts Invitational teams. Colors from
    # the UHSAA school directory (and the Tooele County SD school sheet),
    # tuned so they read on the dark board; alt = the school's second color.
    'CARB':  {'name': 'Carbon',         'color': '#2A63D4', 'alt': '#E8EEEE'},  # blue, white
    'CDRV':  {'name': 'Cedar Valley',   'color': '#DC143C', 'alt': '#8E9AA3'},  # red, black / steel gray
    'MOR':   {'name': 'Morgan',         'color': '#A3324F', 'alt': '#E8EEEE'},  # maroon, white
    'EMERY': {'name': 'Emery',          'color': '#F2B705', 'alt': '#8E9AA3', 'aliases': ['EMER']},  # black, gold, gray
    'UHS':   {'name': 'Uintah',         'color': '#D62B2B', 'alt': '#E8EEEE'},  # red, white
    'MILL':  {'name': 'Millard',        'color': '#2F7BE6', 'alt': '#E8EEEE'},  # blue, white
    'NSHS':  {'name': 'North Summit',   'color': '#8A4FD8', 'alt': '#F2C230'},  # purple, gold
    'SSHS':  {'name': 'South Summit',   'color': '#2E8B47', 'alt': '#E8EEEE'},  # forest green, white
    # Northern Utah teams (Spooky Meet, Nov 2026). Colors from MaxPreps, lifted for the dark board.
    'OGDEN': {'name': 'Ogden',          'color': '#E8682A', 'alt': '#9AA6AB', 'aliases': ['OGDE']},  # orange, black
    'LHS':   {'name': 'Logan',          'color': '#E0405A', 'alt': '#F0B83C'},  # crimson, gold
    'SJCHS': {'name': 'St. Joseph',     'color': '#2FB872', 'alt': '#E0A630', 'aliases': ['SJCH']},  # green, gold
    'BLHS':  {'name': 'Ben Lomond',     'color': '#EE4256', 'alt': '#6FB0F0'},  # red, Columbia blue, white
    'FREM':  {'name': 'Fremont',        'color': '#3D7FE8', 'alt': '#A5ACAF', 'aliases': ['FHS', 'FREMONT', 'FREMT']},  # blue, silver
    # 5A opponents on the 2026-27 Tooele County home-meet schedule
    'WFHS':  {'name': 'West Field',     'color': '#E8682A', 'alt': '#E8EEEE', 'aliases': ['WFIELD', 'WESTF']},  # burnt orange, white (5A R5)
    'WJHS':  {'name': 'West Jordan',    'color': '#1FA5C8', 'alt': '#9AA6AB', 'aliases': ['WJORD', 'WESTJ', 'WJ']},  # teal, black (5A R4)
    # Every other UHSAA 2025-27 3A and 4A school. Colors from MaxPreps (logo when
    # MaxPreps has none), lifted to read on the dark board; codes are guesses at
    # what Meet Manager files use - a school is also matched by its name.
    'LCA':   {'name': 'Layton Christian Academy',  'color': '#D60024', 'alt': '#9AA6AB', 'aliases': ['LCAHS']},  # 3A R12
    'LPA':   {'name': 'Liahona',                   'color': '#0461E4', 'alt': '#C8880A', 'aliases': ['LIAH']},  # 3A R12
    'MANTI': {'name': 'Manti',                     'color': '#D60024', 'alt': '#E8EEEE', 'aliases': ['MANT']},  # 3A R13
    'NSAN':  {'name': 'North Sanpete',             'color': '#D60024', 'alt': '#E8EEEE', 'aliases': ['NSPH']},  # 3A R13
    'UNION': {'name': 'Union',                     'color': '#C8880A', 'alt': '#9AA6AB', 'aliases': ['UNHS', 'UNIO']},  # 3A R13
    'CVHS':  {'name': 'Canyon View',               'color': '#108073', 'alt': '#9AA6AB', 'aliases': ['CANYV']},  # 3A R14
    'DELTA': {'name': 'Delta',                     'color': '#D60024', 'alt': '#9AA6AB', 'aliases': ['DELT']},  # 3A R14
    'JUAB':  {'name': 'Juab',                      'color': '#D60024', 'alt': '#C8880A', 'aliases': ['JUABH']},  # 3A R14
    'PHHS':  {'name': 'Providence Hall',           'color': '#0460DE', 'alt': '#D60024', 'aliases': ['PROVH', 'PHAL']},  # 3A R14
    'RICH':  {'name': 'Richfield',                 'color': '#0461E4', 'alt': '#D60024'},  # 3A R14
    'DCHS':  {'name': 'Deer Creek',                'color': '#0460DE', 'alt': '#9AA6AB', 'aliases': ['DEERC']},  # 4A R8
    'MVHS':  {'name': 'Mountain View',             'color': '#D60024', 'alt': '#C8880A', 'aliases': ['MTNV']},  # 4A R8
    'OREM':  {'name': 'Orem',                      'color': '#0461E4', 'alt': '#C8880A'},  # 4A R8
    'PROVO': {'name': 'Provo',                     'color': '#00824B', 'alt': '#E8EEEE', 'aliases': ['PROV']},  # 4A R8
    'SAHS':  {'name': 'Summit Academy',            'color': '#0460DE', 'alt': '#C8880A', 'aliases': ['SA']},  # 4A R8
    'WASCH': {'name': 'Wasatch',                   'color': '#C8880A', 'alt': '#9AA6AB', 'aliases': ['WASAT', 'WASA']},  # 4A R8
    'CEDAR': {'name': 'Cedar',                     'color': '#D60024', 'alt': '#C8880A', 'aliases': ['CEDHS', 'CCHS']},  # 4A R9 (CCHS = Cedar City in the state list)
    'CRIM':  {'name': 'Crimson Cliffs',            'color': '#0461E4', 'alt': '#D60024', 'aliases': ['CRIMS']},  # 4A R9
    'DHHS':  {'name': 'Desert Hills',              'color': '#C8880A', 'alt': '#9AA6AB', 'aliases': ['DESH']},  # 4A R9
    'DIXIE': {'name': 'Dixie',                     'color': '#0461E4', 'alt': '#E8EEEE', 'aliases': ['DXHS', 'DIXI']},  # 4A R9
    'HURR':  {'name': 'Hurricane',                 'color': '#D60024', 'alt': '#9AA6AB', 'aliases': ['HURHS']},  # 4A R9
    'PVHS':  {'name': 'Pine View',                 'color': '#D60024', 'alt': '#9AA6AB', 'aliases': ['PINEV']},  # 4A R9
    'SCHS':  {'name': 'Snow Canyon',               'color': '#0460DE', 'alt': '#00824B', 'aliases': ['SNOWC']},  # 4A R9
    'UAA':   {'name': 'Utah Arts Academy',         'color': '#90D0F0', 'alt': '#E8EEEE'},  # 4A R9
    'VISTA': {'name': 'Vista School',              'color': '#D01717', 'alt': '#E8EEEE', 'aliases': ['VS']},  # 4A R9
    'CITYA': {'name': 'City Academy',              'color': '#909050', 'alt': '#277527'},  # 4A R10
    'CTWD':  {'name': 'Cottonwood',                'color': '#C8880A', 'alt': '#9AA6AB', 'aliases': ['COTT', 'COLT']},  # 4A R10
    'EAST':  {'name': 'East',                      'color': '#D60024', 'alt': '#E8EEEE'},  # 4A R10
    'HIGH':  {'name': 'Highland',                  'color': '#C8880A', 'alt': '#9AA6AB', 'aliases': ['HIGHL']},  # 4A R10
    'JORD':  {'name': 'Jordan',                    'color': '#D60024', 'alt': '#9AA6AB', 'aliases': ['JORDN', 'JOR']},  # 4A R10
    'JDCHS': {'name': 'Juan Diego',                'color': '#0460DE', 'alt': '#1580A5', 'aliases': ['JDIEGO', 'JD']},  # 4A R10
    'JMCHS': {'name': 'Judge Memorial',            'color': '#D60024', 'alt': '#C8880A', 'aliases': ['JUDGE', 'JM']},  # 4A R10
    'MURR':  {'name': 'Murray',                    'color': '#CC4E10', 'alt': '#9AA6AB', 'aliases': ['MHS']},  # 4A R10
    'PCHS':  {'name': 'Park City',                 'color': '#D60024', 'alt': '#E8EEEE', 'aliases': ['PARKC']},  # 4A R10
    # Every 5A (regions 4-7) and 2A school in the state Team Manager list on
    # utahswimcoach.com, under the codes that list uses. Colors from MaxPreps,
    # lifted to read on the dark board.
    'CYP':  {'name': 'Cyprus',                   'color': '#0460DE', 'alt': '#C8880A'},  # 5A R4 (MaxPreps #022C66, #C8880A)
    'GRAN': {'name': 'Granger',                  'color': '#D60024', 'alt': '#0461E4'},  # 5A R4 (MaxPreps #CC0022, #034CB2)
    'HILL': {'name': 'Hillcrest',                'color': '#00824B', 'alt': '#E8EEEE'},  # 5A R4 (MaxPreps #00824B, #FFFFFF)
    'HNTR': {'name': 'Hunter',                   'color': '#0460DE', 'alt': '#9AA6AB'},  # 5A R4 (MaxPreps #022C66, #454444)
    'KHS':  {'name': 'Kearns',                   'color': '#C8880A', 'alt': '#00824B'},  # 5A R4 (MaxPreps #C8880A, #00824B)
    'TAYL': {'name': 'Taylorsville',             'color': '#0461E4', 'alt': '#C8880A'},  # 5A R4 (MaxPreps #034CB2, #C8880A)
    'WEST': {'name': 'West',                     'color': '#D60024', 'alt': '#9AA6AB'},  # 5A R4 (MaxPreps #CC0022, #222222)
    'BEHS': {'name': 'Box Elder',                'color': '#7B52CE', 'alt': '#E8EEEE'},  # 5A R5 (MaxPreps #754ACC, #FFFFFF)
    'BONN': {'name': 'Bonneville',               'color': '#0460DE', 'alt': '#C8880A'},  # 5A R5 (MaxPreps #022C66, #C8880A)
    'CLEA': {'name': 'Clearfield',               'color': '#00824B', 'alt': '#E8EEEE'},  # 5A R5 (MaxPreps #00824B, #FFFFFF)
    'NORT': {'name': 'Northridge',               'color': '#D60024', 'alt': '#9AA6AB'},  # 5A R5 (MaxPreps #CC0022, #454444)
    'ROY':  {'name': 'Roy',                      'color': '#C8880A', 'alt': '#9AA6AB'},  # 5A R5 (MaxPreps #C8880A, #222222)
    'ALTA': {'name': 'Alta',                     'color': '#9AA6AB', 'alt': '#E8EEEE'},  # 5A R6 (MaxPreps #222222, #737272)
    'BNTF': {'name': 'Bountiful',                'color': '#D60024', 'alt': '#9AA6AB'},  # 5A R6 (MaxPreps #CC0022, #454444)
    'OLY':  {'name': 'Olympus',                  'color': '#00824B', 'alt': '#9AA6AB'},  # 5A R6 (MaxPreps #00824B, #454444)
    'SKY':  {'name': 'Skyline',                  'color': '#0460DE', 'alt': '#C8880A'},  # 5A R6 (MaxPreps #022C66, #C8880A)
    'VHS':  {'name': 'Viewmont',                 'color': '#D60024', 'alt': '#C8880A'},  # 5A R6 (MaxPreps #CC0022, #C8880A)
    'WXHS': {'name': 'Woods Cross',              'color': '#0461E4', 'alt': '#D60024'},  # 5A R6 (MaxPreps #034CB2, #CC0022)
    'MMHS': {'name': 'Maple Mountain',           'color': '#D60024', 'alt': '#C8880A'},  # 5A R7 (MaxPreps #8F0018, #C8880A)
    'PAYS': {'name': 'Payson',                   'color': '#9AA6AB', 'alt': '#00824B'},  # 5A R7 (MaxPreps #454444, #00824B)
    'PGHS': {'name': 'Pleasant Grove',           'color': '#0461E4', 'alt': '#E8EEEE'},  # 5A R7 (MaxPreps #034CB2, #FFFFFF)
    'SFHS': {'name': 'Spanish Fork',             'color': '#D60024', 'alt': '#9AA6AB'},  # 5A R7 (MaxPreps #CC0022, #454444)
    'SHHS': {'name': 'Salem Hills',              'color': '#0460DE', 'alt': '#1580A5'},  # 5A R7 (MaxPreps #022C66, #1580A5)
    'SPRV': {'name': 'Springville',              'color': '#0460DE', 'alt': '#D60024'},  # 5A R7 (MaxPreps #022C66, #CC0022)
    'TIMP': {'name': 'Timpview',                 'color': '#D5350B', 'alt': '#0461E4'},  # 5A R7 (MaxPreps #D5350B, #034CB2)
    'GVHS': {'name': 'Gunnison Valley',          'color': '#0461E4', 'alt': '#E8EEEE'},  # 2A R15 (MaxPreps #034CB2, #FFFFFF)
    'VA':   {'name': 'Vanguard Academy',         'color': '#7B52CE', 'alt': '#0461E4'},  # 2A R16 (MaxPreps #754ACC, #034CB2)
    'WA':   {'name': 'Wasatch Academy',          'color': '#D5350B', 'alt': '#9AA6AB'},  # 2A R16 (MaxPreps #D5350B, #222222)
    'RH':   {'name': 'Rowland Hall',             'color': '#00824B', 'alt': '#E8EEEE'},  # 2A R17 (MaxPreps #00824B, #FFFFFF)
    'HA':   {'name': 'Havenwood Academy',        'color': '#5FD3C6', 'alt': '#9AA6AB'},  # 2A R20 (no MaxPreps page; placeholder color)
}

# Board-safe fallback colors for teams nobody has configured yet, handed out
# in order of first appearance so a meet's colors are stable.
FALLBACK_PALETTE = [
    '#F2A33A', '#5FD3C6', '#E57AB8', '#9FD356', '#8FA8FF', '#FF7F6B',
    '#C9B3FF', '#4FC3F7', '#FFE066', '#B0E0A8', '#FFB3C7', '#A0C4D8',
]


# ---------------------------------------------------------------- one school, several codes
# Meet Manager team codes are chosen per meet: Stansbury is SHS in one file
# and STAN in another. Colors and logos belong to the school, so every code is
# mapped to one "home" code: by the alias lists (built in or typed on the
# Team Colors page), else by the school name in the .hy3 matching a known one.
_NAME_NOISE = __import__('re').compile(
    r"\b(high|school|hs|swim(ming)?|team|and|dive|diving|club|the|academy)\b", __import__('re').I)


def school_key(name):
    """'Stansbury High School Swim Team' -> 'stansbury'."""
    n = _NAME_NOISE.sub(' ', (name or '').lower())
    return ' '.join(__import__('re').findall(r'[a-z0-9]+', n))


def _base_table(settings):
    merged = {k: dict(v, auto=False, aliases=list(v.get('aliases', []))) for k, v in DEFAULT_TEAM_COLORS.items()}
    for code, v in (settings.get('team_colors') or {}).items():
        base = merged.get(code, {'name': '', 'color': '', 'alt': '', 'aliases': []})
        aliases = v.get('aliases')
        merged[code] = {
            'name': v.get('name', base['name']),
            'color': v.get('color') or base['color'],
            'alt': v.get('alt') or base.get('alt', ''),
            # saved aliases add to the built-in ones, so a code added in an update still works
            'aliases': list(dict.fromkeys(list(base.get('aliases', [])) + list(aliases or []))),
            'auto': False,
        }
    return merged


# Codes moved to match the state Team Manager list (utahswimcoach.com):
# old built-in code -> (school name it held, new home code)
NEW_BUILTIN_2026_11 = ('CYP', 'GRAN', 'HILL', 'HNTR', 'KHS', 'TAYL', 'WEST', 'BEHS', 'BONN', 'CLEA', 'NORT',
                       'ROY', 'ALTA', 'BNTF', 'OLY', 'SKY', 'VHS', 'WXHS', 'MMHS', 'PAYS', 'PGHS', 'SFHS',
                       'SHHS', 'SPRV', 'TIMP', 'GVHS', 'VA', 'WA', 'RH', 'HA')
MOVED_CODES = {'CCHS': ('Crimson Cliffs', 'CRIM'), 'TIMP': ('Timpanogos', 'THS')}


def migrate_team_codes(settings):
    """Move saved Team Colors rows off codes that now belong to another school
    (CCHS was Crimson Cliffs, TIMP was Timpanogos). Returns True if changed."""
    saved = settings.get('team_colors') or {}
    changed = False
    for old, (name, new) in MOVED_CODES.items():
        row = saved.get(old)
        if not row or (row.get('name') or '').strip().lower() != name.lower():
            continue
        row = dict(row)
        aliases = [a for a in row.get('aliases', []) if a.upper() not in (old, new)]
        if new in saved:  # keep what was typed for the new code, add the aliases
            keep = dict(saved[new])
            keep['aliases'] = list(dict.fromkeys(list(keep.get('aliases', [])) + aliases))
            if not (keep.get('name') or '').strip():
                keep['name'] = row.get('name')
            saved[new] = keep
        else:
            row['aliases'] = aliases
            saved[new] = row
        del saved[old]
        changed = True
    # a school that just got built-in colors keeps none of the automatic
    # palette colors that were saved for it before (Rowland Hall's orange)
    for code in NEW_BUILTIN_2026_11:
        row = saved.get(code)
        if row and (row.get('color') or '').upper() in FALLBACK_PALETTE:
            saved[code] = dict(row, color='', alt='')
            changed = True
    if changed:
        settings['team_colors'] = saved
    return changed


def canonical_codes(settings, codes, team_names=None):
    """{code: home_code} for the given meet codes (home_code == code when the
    code is its own school). team_names: {code: full name} from the .hy3."""
    table = _base_table(settings)
    owner = {}
    for key, v in table.items():
        for a in v.get('aliases', []):
            a = (a or '').strip().upper()
            if a and a != key:
                owner.setdefault(a, key)
    by_name = {}
    for key, v in table.items():
        k = school_key(v.get('name'))
        if k:
            by_name.setdefault(k, key)
    out = {}
    for code in codes:
        if not code:
            continue
        # a saved row with no school name (an auto color that got saved with
        # the form) doesn't outrank the school that lists this code as an alias
        k = school_key((team_names or {}).get(code, ''))
        if code in table and not (code in owner and not (table[code].get('name') or '').strip()):
            out[code] = code
        elif code in owner:
            out[code] = owner[code]
        else:
            out[code] = by_name.get(k, code) if k else code
        # the meet file's school name outranks a code that belongs to another
        # school (a Tooele file using THS, which is Timpanogos in the state list)
        named = by_name.get(k) if k else None
        if named and named != out[code] and school_key((table.get(out[code]) or {}).get('name')) != k:
            out[code] = named
    return out


def alias_codes(settings, home):
    """Every code known for a school: the home code plus its aliases."""
    v = _base_table(settings).get(home, {})
    return [home] + [a.upper() for a in v.get('aliases', []) if a and a.upper() != home]


def team_colors(settings, schedule_teams=(), team_names=None):
    """Merge defaults, saved overrides and auto-assigned colors for any team
    code in the schedule. A code that is another name for a known school gets
    that school's entry (marked alias_of). Returns {code: {name, color, alt, auto}}."""
    merged = _base_table(settings)
    home = canonical_codes(settings, schedule_teams, team_names)
    for code, h in home.items():
        if h != code and h in merged:
            merged[code] = dict(merged[h], alias_of=h, aliases=[])
    used = {v['color'].upper() for v in merged.values() if v.get('color')}
    palette = [c for c in FALLBACK_PALETTE if c.upper() not in used]
    i = 0
    for code in schedule_teams:
        if not code or code in merged:
            continue
        color = palette[i % len(palette)] if palette else FALLBACK_PALETTE[i % len(FALLBACK_PALETTE)]
        merged[code] = {'name': '', 'color': color, 'alt': '', 'auto': True}
        i += 1
    # A school with no name typed in (a saved row with the name left blank, or
    # an automatic color) still gets one, so boards show "MILLARD" not "MILL":
    # the built-in name, else the meet file's team name without "High School".
    suffix = re.compile(r'\s+(high\s+school|h\.?\s*s\.?|high|school|swim(ming)?(\s+team)?)\s*$', re.I)
    for code, v in merged.items():
        if (v.get('name') or '').strip():
            continue
        home_code = v.get('alias_of') or code
        nm = (DEFAULT_TEAM_COLORS.get(home_code) or {}).get('name', '')
        if not nm:
            full = ((team_names or {}).get(code) or (team_names or {}).get(home_code) or '').strip()
            for _ in range(3):
                full = suffix.sub('', full).strip()
            nm = full
        if nm:
            merged[code] = dict(v, name=nm)
    return merged


def schedule_teams(event_info):
    """Team codes in order of first appearance in the schedule."""
    seen = []
    for key in sorted(event_info.teams_uncombined or event_info.teams):
        for lane in sorted(event_info.teams.get(key, {})):
            code = (event_info.teams[key][lane] or '').strip()
            if code and code not in seen:
                seen.append(code)
    return seen


def heat_order(event_info):
    """Every (event, heat) that actually swims, in order. Heats merged into
    another by Combine Events are skipped - they swim as the destination."""
    combined_sources = {s for s, d in event_info.combined.items() if s != d}
    return [k for k in sorted(event_info.events) if k not in combined_sources]


def next_heats(event_info, current, count=2):
    """The `count` heats after `current`. If `current` isn't in the schedule
    (console on an event we don't have), start from the next one after it."""
    order = heat_order(event_info)
    if not order:
        return []
    if current in order:
        i = order.index(current) + 1
    else:
        # Combined source -> treat as its destination
        dest = event_info.combined.get(current)
        if dest in order:
            i = order.index(dest) + 1
        else:
            i = next((n for n, k in enumerate(order) if k > current), len(order))
    return order[i:i + count]


def heat_count(event_info, event_number):
    return len([k for k in heat_order(event_info) if k[0] == event_number])


def lanes_for(event_info, key, num_lanes):
    e, h = key
    out = []
    # Never hide a swimmer: if the start list uses lanes past the configured
    # pool width (e.g. num_lanes left at 6 in an 8-lane pool), show them.
    occupied = [l for l, n in event_info.events.get(key, {}).items() if n or event_info.get_team_code(e, h, l)]
    last = max([max(num_lanes, 1)] + occupied)
    for lane in range(1, last + 1):
        seed = event_info.get_seed_time(e, h, lane)
        out.append({
            'lane': lane,
            'name': event_info.get_display_string(e, h, lane),
            'team': event_info.get_team_code(e, h, lane),
            'seed': seed if seed is not None else '',
            'legs': event_info.get_relay_legs(e, h, lane) if hasattr(event_info, 'get_relay_legs') else [],
            'leg_names': event_info.get_relay_leg_names(e, h, lane) if hasattr(event_info, 'get_relay_leg_names') else [],
        })
    return out


def board_payload(event_info, settings, current):
    """Extra fields merged into the update_scoreboard message."""
    num_lanes = int(settings.get('num_lanes', 8) or 8)
    upcoming = next_heats(event_info, current, 2)
    payload = {
        'heat_count': heat_count(event_info, current[0]),
        'current_in_schedule': current in event_info.events,
        'next_event': '', 'next_heat': '', 'next_event_name': '',
        'next_heat_count': 0, 'next_lanes': [],
        'then_event': '', 'then_heat': '', 'then_event_name': '',
    }
    if upcoming:
        e, h = upcoming[0]
        payload.update({
            'next_event': e, 'next_heat': h,
            'next_event_name': event_info.get_event_name(e),
            'next_heat_count': heat_count(event_info, e),
            'next_lanes': lanes_for(event_info, upcoming[0], num_lanes),
        })
    if len(upcoming) > 1:
        e, h = upcoming[1]
        payload.update({'then_event': e, 'then_heat': h,
                        'then_event_name': event_info.get_event_name(e)})
    return payload


# ---------------------------------------------------------------- colour clash rule
def _lin(c):
    c /= 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _oklab(hexc):
    r, g, b = (_lin(int(hexc[i:i + 2], 16)) for i in (1, 3, 5))
    l = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
            1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
            0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s)


def delta_e(a, b):
    A, B = _oklab(a), _oklab(b)
    return 100 * sum((x - y) ** 2 for x, y in zip(A, B)) ** 0.5


MIN_SEPARATION = 15


def _from_oklab(L, a, b):
    l, m, s = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3, (L - 0.1055613458 * a - 0.0638541728 * b) ** 3, \
        (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    rgb = (4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
           -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
           -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s)
    if any(v < -0.001 or v > 1.001 for v in rgb):
        return None                              # outside what a screen can show
    enc = lambda v: 12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055
    return '#' + ''.join('%02X' % round(max(0, min(1, enc(max(0.0, v)))) * 255) for v in rgb)


def _nudge(hexc, taken):
    """A school whose color and alternate both clash with schools already on the board (three reds in one meet):
    the nearest color to its own - turned round the color wheel a little, or lighter/darker - that stands apart
    from every color taken. Falls back to whichever candidate stands furthest apart."""
    import math
    L, a, b = _oklab(hexc)
    C, h = max(math.hypot(a, b), 0.12), math.atan2(b, a)     # greys get some color so the wheel means something
    best, best_key = hexc, None
    for dh in range(0, 181, 10):
        for sign in ((1, -1) if dh else (1,)):
            for dL in (0, 0.08, -0.08, 0.15, -0.15):
                hh = h + math.radians(sign * dh)
                c = _from_oklab(min(0.95, max(0.35, L + dL)), C * math.cos(hh), C * math.sin(hh))
                if not c:
                    continue
                sep = min(delta_e(x, c) for x in taken)
                cost = delta_e(hexc, c)
                key = (sep >= MIN_SEPARATION + 3, -cost if sep >= MIN_SEPARATION + 3 else sep)
                if best_key is None or key > best_key:
                    best, best_key = c, key
    return best
_HEX = __import__('re').compile(r'^#[0-9a-fA-F]{6}$')


def resolved_colors(colors, meet_teams, home=''):
    """Same rule as the meet board page: home team keeps its primary; a team
    too close (OKLab dE < 15) to one already assigned takes its alternate if
    that clears, and an auto-colored team takes the palette color farthest
    from everything assigned. Returns {code: hex} for the meet's teams."""
    order = list(meet_teams)
    if home in order:
        order.remove(home)
        order.insert(0, home)
    taken, out = [], {}
    for code in order:
        t = colors.get(code) or {}
        pick = t.get('color', '')
        if not _HEX.match(pick or ''):
            continue
        if any(delta_e(c, pick) < MIN_SEPARATION for c in taken):
            alt = t.get('alt', '')
            if _HEX.match(alt or '') and all(delta_e(c, alt) >= MIN_SEPARATION for c in taken):
                pick = alt
            elif t.get('auto'):
                pick = max(FALLBACK_PALETTE, key=lambda c: min(delta_e(x, c) for x in taken))
            else:
                pick = _nudge(pick, taken)
        taken.append(pick)
        out[code] = pick
    return out


# ---------------------------------------------------------------- warm-up slide
def _pretty_school(name):
    """'TOOELE HIGH SCHOOL' -> 'Tooele High School' (keeps short all-caps like 'HS')."""
    name = (name or '').strip()
    if name.isupper() and len(name) > 4:
        name = ' '.join(w if len(w) <= 2 else w.capitalize() for w in name.split())
    return name


def slide_teams(settings, meet_teams, team_names=None, logos=None):
    """Teams for the warm-up slide: one entry per school (STAN and SHS are the
    same school, so it appears once), in schedule order.
    -> [{code, name, color, logo}] where logo is the cache-busting mtime or None."""
    team_names = team_names or {}
    logos = logos or {}
    colors = team_colors(settings, meet_teams, team_names)
    home = canonical_codes(settings, meet_teams, team_names)
    out, seen = [], set()
    for code in meet_teams or []:
        school = home.get(code, code)
        if not code or school in seen:
            continue
        seen.add(school)
        c = colors.get(code) or colors.get(school) or {}
        name = (team_names.get(code) or team_names.get(school) or c.get('name') or code)
        out.append({'code': code, 'name': _pretty_school(name), 'color': c.get('color') or '',
                    'logo': logos.get(code) or logos.get(school)})
    return out


def slide_start(settings, now=None):
    """The warm-up slide's start time for today (HH:MM). The meet's first day: the start time set for the slide.
    A later day of a multi-day meet: that day's first session start from MeetDeck (day 2 starting at 9, not at day 1's 3)."""
    import datetime as _dt
    now = now or _dt.datetime.now()
    day = now.strftime('%Y-%m-%d')
    meet = settings.get('schedule_meet') or {}
    first = str(meet.get('date') or '')[:10]
    typed = (settings.get('warmup_start') or '').strip()
    if first and day != first:
        today = sorted(str(s.get('start') or '') for s in (meet.get('sessions') or [])
                       if isinstance(s, dict) and str(s.get('date') or '')[:10] == day and s.get('start'))
        if today:
            return today[0]
    return typed


def slide_day(settings, meet_info, now=None):
    """The date the slide shows: today when it's one of the meet's session days, else the meet's date."""
    import datetime as _dt
    day = (now or _dt.datetime.now()).strftime('%Y-%m-%d')
    meet = settings.get('schedule_meet') or {}
    if any(str(s.get('date') or '')[:10] == day for s in (meet.get('sessions') or []) if isinstance(s, dict)):
        return day
    return (meet_info or {}).get('date') or ''


def slide_payload(settings, meet_info, teams):
    """What the warm-up slide shows. Typed values on Settings win over the
    meet file; the start time is HH:MM (24 h) and is shown in local time."""
    meet_info = meet_info or {}
    return {
        'on': bool(settings.get('warmup_slide_on')),
        'title': (settings.get('warmup_title') or settings.get('meet_title') or meet_info.get('name') or '').strip(),
        'subtitle': (settings.get('warmup_subtitle') or meet_info.get('facility') or '').strip(),
        'start': slide_start(settings),
        'date': slide_day(settings, meet_info),
        'teams': teams,
        'speed': slide_speed(settings),
        'hold': slide_hold(settings),
        'stream_layout': slide_layout(settings),
        'big_pct': slide_big_pct(settings),
    }


STREAM_LAYOUTS = ('big', 'band', 'full')   # warm-ups on the stream: a big panel, a band along the bottom, the whole picture
BIG_MIN, BIG_MAX, BIG_DEFAULT = 40, 100, 75  # big panel: percent of the screen's width


def slide_layout(settings):
    v = settings.get('warmup_stream', 'big')
    return v if v in STREAM_LAYOUTS else 'big'


def slide_big_pct(settings):
    return _clamp(settings.get('warmup_big_pct', BIG_DEFAULT), BIG_MIN, BIG_MAX, BIG_DEFAULT)


SPEED_MIN, SPEED_MAX, SPEED_DEFAULT = 5, 120, 30   # TV scroll, px per second at 1080p
HOLD_MIN, HOLD_MAX, HOLD_DEFAULT = 3, 30, 7        # stream band, seconds per heat


def _clamp(v, lo, hi, default):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    if v != v:   # NaN
        return default
    return max(lo, min(hi, v))


def slide_speed(settings):
    return _clamp(settings.get('warmup_speed', SPEED_DEFAULT), SPEED_MIN, SPEED_MAX, SPEED_DEFAULT)


def slide_hold(settings):
    return _clamp(settings.get('warmup_hold', HOLD_DEFAULT), HOLD_MIN, HOLD_MAX, HOLD_DEFAULT)


def slide_events(event_info, num_lanes=8):
    """Every event in swim order with its heats and the swimmers in each lane,
    for the warm-up listing. Empty lanes are left out.
    -> [{event, name, heats: [{heat, count, lanes: [{lane, name, team, legs}]}]}]"""
    out, by_event = [], {}
    for e, h in heat_order(event_info):
        lanes = [{'lane': l['lane'], 'name': l['name'], 'team': l['team'],
                  'legs': [x for x in (l.get('legs') or []) if x]}
                 for l in lanes_for(event_info, (e, h), num_lanes) if (l['name'] or '').strip() or l['team']]
        if not lanes:
            continue
        ev = by_event.get(e)
        if ev is None:
            ev = by_event[e] = {'event': e, 'name': event_info.get_event_name(e) or '', 'heats': []}
            out.append(ev)
        ev['heats'].append({'heat': h, 'lanes': lanes})
    for ev in out:
        for hh in ev['heats']:
            hh['count'] = len(ev['heats'])
    return out


# ---------------------------------------------------------------- state cuts
# UHSAA has no fixed state qualifying times: each classification takes the 32
# fastest per individual event (20 relays) from the season's Top 100 lists.
# "Last year's state cut" is therefore the slowest seed that made last
# February's state psych sheet. These are the Feb 2026 numbers (4A and 3A
# psych sheets on uhsaa.org, 2/13-14/2026); editable on Meet Files.
# Stroke codes follow the .st2 / hy3 mapping: 1 free, 2 back, 3 breast, 4 fly, 5 IM/medley.
HS_EVENTS = [
    (5, 200, True, '200 Medley Relay'),
    (1, 200, False, '200 Freestyle'),
    (5, 200, False, '200 IM'),
    (1, 50, False, '50 Freestyle'),
    (4, 100, False, '100 Butterfly'),
    (1, 100, False, '100 Freestyle'),
    (1, 500, False, '500 Freestyle'),
    (1, 200, True, '200 Free Relay'),
    (2, 100, False, '100 Backstroke'),
    (3, 100, False, '100 Breaststroke'),
    (1, 400, True, '400 Free Relay'),
]
SEX_NAMES = {2: 'Women', 1: 'Men'}
STATE_CUTS_YEAR = '2026'


def _cuts_table(rows):
    """[(girls, boys), ...] in HS_EVENTS order -> {key: seconds}."""
    out = {}
    for (stroke, dist, relay, _n), (g, b) in zip(HS_EVENTS, rows):
        out['%d|%d|%d|%s' % (2, stroke, dist, 'R' if relay else 'I')] = parse_swim_time(g)
        out['%d|%d|%d|%s' % (1, stroke, dist, 'R' if relay else 'I')] = parse_swim_time(b)
    return out


# Slowest seed on the Feb 2026 state psych sheets. In 3A some relays (and the
# boys 100 back) had fewer entries than spots, so every entry made it: the
# slowest seed there is just the slowest team that entered.
_STATE_2026 = {
    '4A': [('2:10.32', '1:50.39'), ('2:20.16', '2:00.82'), ('2:43.25', '2:23.41'), ('27.95', '24.55'),
           ('1:12.56', '1:00.36'), ('1:02.24', '54.89'), ('6:26.71', '5:40.86'), ('1:54.99', '1:38.54'),
           ('1:13.04', '1:03.30'), ('1:21.03', '1:10.96'), ('4:18.02', '3:35.87')],
    '3A': [('2:49.68', '2:02.89'), ('2:53.53', '2:33.19'), ('3:34.23', '3:11.02'), ('33.85', '29.17'),
           ('1:51.47', '1:33.48'), ('1:35.41', '1:14.87'), ('8:03.65', '7:17.28'), ('2:27.27', '2:06.27'),
           ('1:37.92', '1:40.08'), ('1:38.93', '1:24.78'), ('5:30.14', '4:56.08')],
}
CLASSES = ['6A', '5A', '4A', '3A', '2A']

# UHSAA 2025-27 alignment (home codes from DEFAULT_TEAM_COLORS). Region 11 is
# 4A; Grantsville is 3A Region 12 with Morgan. Override per team on Meet Files.
DEFAULT_TEAM_CLASS = {
    'TOOEL': '4A', 'STAN': '4A', 'DPEAK': '4A', 'GHS': '3A',
    'BRHS': '4A', 'SVHS': '4A', 'MCHS': '4A', 'RIDGE': '4A', 'GCHS': '4A',
    'MOR': '3A', 'OGDEN': '3A', 'LHS': '3A', 'BLHS': '3A', 'SJCHS': '2A', 'FREM': '5A', 'WFHS': '5A', 'WJHS': '5A', 'MILL': '2A',
    # rest of 3A/4A (Wasatch swims up in 6A Region 3)
    'DCHS': '4A', 'MVHS': '4A', 'OREM': '4A', 'PROVO': '4A', 'SAHS': '4A', 'THS': '4A',
    'UHS': '4A', 'WASCH': '6A', 'CEDAR': '4A', 'CRIM': '4A', 'DHHS': '4A', 'DIXIE': '4A',
    'HURR': '4A', 'PVHS': '4A', 'SCHS': '4A', 'UAA': '4A', 'VISTA': '4A', 'CTWD': '4A',
    'EAST': '4A', 'HIGH': '4A', 'JORD': '4A', 'JDCHS': '4A', 'JMCHS': '4A', 'MURR': '4A',
    'PCHS': '4A', 'CITYA': '4A', 'LCA': '3A', 'LPA': '3A', 'CARB': '3A', 'EMERY': '3A',
    'MANTI': '3A', 'NSAN': '3A', 'UNION': '3A', 'CVHS': '3A', 'DELTA': '3A', 'JUAB': '3A',
    'PHHS': '3A', 'RICH': '3A',
    # 5A regions 4-7 and 2A, as grouped on utahswimcoach.com
    'CYP': '5A', 'GRAN': '5A', 'HILL': '5A', 'HNTR': '5A', 'KHS': '5A', 'TAYL': '5A', 'WEST': '5A',
    'BEHS': '5A', 'BONN': '5A', 'CLEA': '5A', 'NORT': '5A', 'ROY': '5A',
    'ALTA': '5A', 'BNTF': '5A', 'OLY': '5A', 'SKY': '5A', 'VHS': '5A', 'WXHS': '5A',
    'MMHS': '5A', 'PAYS': '5A', 'PGHS': '5A', 'SFHS': '5A', 'SHHS': '5A', 'SPRV': '5A', 'TIMP': '5A',
    'GVHS': '2A', 'NSHS': '2A', 'SSHS': '2A', 'VA': '2A', 'WA': '2A', 'RH': '2A', 'HA': '2A',
}


def builtin_state_cuts():
    return {c: _cuts_table(rows) for c, rows in _STATE_2026.items()}


FALLBACK_HOST = 'host'


def default_state_cuts():
    # fallback_class: for teams with no classification (intra-squad "Black vs
    # Blue" meets, clubs, unknown visitors) - the host team's class by default
    # header only on the meet board ("last season qualifying time"), no lane tags
    return {'on': True, 'label': '', 'classes': builtin_state_cuts(), 'team_class': {},
            'fallback_class': FALLBACK_HOST, 'fb_v': 2, 'v': 2}


def resolve_fallback(cuts, home_cls):
    """The class unclassified teams race: the host's (4A if the host has none), a fixed class, or '' for none."""
    fb = (cuts or {}).get('fallback_class', FALLBACK_HOST)
    if fb == FALLBACK_HOST:
        return home_cls or '4A'
    return fb or ''


def migrate_state_cuts(cuts):
    """v0.2.40 kept one table ({on, label, times}); now it's one per class.
    Anything typed into the old table becomes the 4A table's overrides."""
    if isinstance(cuts, dict) and cuts.get('v') == 2:
        cuts.setdefault('fallback_class', FALLBACK_HOST)
        if cuts.get('fb_v') != 2:           # the old fixed 4A default becomes "same as the host team"
            if cuts['fallback_class'] == '4A':
                cuts['fallback_class'] = FALLBACK_HOST
            cuts['fb_v'] = 2
        return cuts
    old = cuts if isinstance(cuts, dict) else {}
    new = default_state_cuts()
    typed = old.get('times') or {}
    new['classes']['4A'].update(typed)
    new['label'] = old.get('label', '') or ''
    new['on'] = False
    return new


def team_class_map(cuts, codes, canon):
    """{meet code: class} for the given codes. canon = {code: home code}."""
    over = (cuts or {}).get('team_class') or {}
    out = {}
    for c in codes:
        home = canon.get(c, c)
        cls = over.get(home, over.get(c, DEFAULT_TEAM_CLASS.get(home, DEFAULT_TEAM_CLASS.get(c, ''))))
        if cls:
            out[c] = cls
    return out


def cut_key(sex, stroke, distance, relay):
    return '%d|%d|%d|%s' % (sex, stroke, distance, 'R' if relay else 'I')


def parse_swim_time(text):
    """'1:52.34' / '52.3' / '1:52' -> seconds; '' -> None; junk -> ValueError."""
    t = str(text or '').strip()
    if not t:
        return None
    m = re.match(r'^(?:(\d{1,2}):)?(\d{1,2}(?:\.\d{1,2})?)$', t)
    if not m or (m.group(1) and float(m.group(2)) >= 60):
        raise ValueError('not a swim time: %r' % t)
    secs = (int(m.group(1)) * 60 if m.group(1) else 0) + float(m.group(2))
    if secs <= 0:
        raise ValueError('not a swim time: %r' % t)
    return round(secs, 2)


def format_swim_time(secs):
    if secs is None:
        return ''
    secs = round(float(secs) + 1e-9, 2)
    m, s = int(secs // 60), secs - int(secs // 60) * 60
    return '%d:%05.2f' % (m, s) if m else '%.2f' % s


def state_cut_for(meta, cuts, classes):
    """The state cut(s) for an event, one per classification in `classes`
    (in the order given) and sex (girls first): [{cls, sex, time, seconds}].
    Empty when the feature is off, the event is unknown, or no time is set."""
    cuts = cuts or {}
    if not meta or not cuts.get('on'):
        return []
    stroke, dist = meta.get('stroke_code'), meta.get('distance')
    if not stroke or not dist:
        return []
    tables = cuts.get('classes') or {}
    out = []
    for cls in classes:
        times = tables.get(cls) or {}
        for sex in sorted(meta.get('sex_codes') or [], key=lambda c: 0 if c == 2 else 1):
            v = times.get(cut_key(sex, stroke, dist, bool(meta.get('relay'))))
            if v:
                out.append({'cls': cls, 'sex': SEX_NAMES.get(sex, ''), 'time': format_swim_time(v), 'seconds': v})
    return out
