# Job board design system: Pépite

The look is called Pépite: warm ink on paper, with gold kept for what the
sieve keeps (the best offers, the selected row, the main figure of a panel).
The visual identity is not final: `src/desk/static/design-system.css` starts
with a block of tokens (`--color-*`, `--font-*`, `--radius-*`), and changing
the look must only take changing that block. Pages use the tokens, never
literal colours.

The reference mockups (every page, the first-run questionnaire, the dark
theme) are a Design canvas on claude.ai, "Tamis Jobs — pistes de style". The
pages move to it one pull request at a time; until a page has moved, its own
stylesheet still holds some of the previous look, on top of these tokens.

## Text

Three faces, served locally from `src/desk/static/` with their licences:

| Role | Face | File |
| --- | --- | --- |
| Body, forms, navigation | Inter | `InterVariable.woff2`, `Inter-LICENSE.txt` |
| Titles and card headings | Space Grotesk | `SpaceGrotesk.woff2`, `SpaceGrotesk-LICENSE.txt` |
| Scores, figures, small labels | JetBrains Mono | `JetBrainsMono.woff2`, `JetBrainsMono-LICENSE.txt` |

Space Grotesk and JetBrains Mono are the Latin subsets of their variable
fonts (SIL Open Font License 1.1), as published by Fontsource.

| Use | Size | Weight |
| --- | --- | --- |
| Body text | 14 px | 400 |
| Navigation | 14 px | 400, 500 active |
| Page title | 30 px (26 px on a phone) | 700 |
| Card heading | 17 px | 600 |
| Small label (uppercase, mono) | 11 px | 500 |
| Figure in an indicator | 30 px mono | 700 |

The interface text is translated (French and English): pages mark their text
as `{{English text}}` and scripts call `t()`; see the Languages section of the
README. Layouts must leave room for the longer of the two languages.

## Icons

`shell.js` provides the shared SVGs: 24 × 24 grid, no fill, 1.6-unit stroke,
round caps and joins, following the text colour. The brand mark is the sieve
(`sieve`). Decorative SVGs are hidden from screen readers; their controls keep
an accessible label.

## Shell

A 232 px sidebar: the brand, two sections of navigation, and at its foot one
account row (avatar, name, address). The row opens the account menu above
it: my account, administration (admins only), installing the app, language,
signing out. Escape, a click elsewhere or focus leaving closes it; the arrows
move between its entries. The current page in the navigation is ink on
paper inverted; the account row is marked when the page is the account or
the administration.

Below 1000 px the sidebar becomes a drawer opened from the top bar.

## Components

Buttons and fields have 6 px corners, cards 10 px; chips are 4 px tags.
Segmented controls are joined buttons, the pressed one in ink. Indicators
are flat cards: a label, a mono figure, a caption. A selected item gets an
ink border and a gold offset shadow (`--shadow-picked`).

`tests/design_system_browser.py` checks the domain interactions, local font
loading, the account menu, the absence of overflow and viewport occupancy at
390, 768, 1024, 1440, 1920, 2560 and 3440 px.
