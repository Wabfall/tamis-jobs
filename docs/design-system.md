# Job board design system

The theme takes after the dashboard `dashboard-black-grey/HQp74b5W0AAVZY5.jpg`
from the `design-systems` folder. The grey margin around the screenshot is a
presentation backdrop. The application fills the viewport, with no outer
margin, maximum width, outline or rounding around the page. Cards and the
content panel keep their inner rounded corners.

## Text

The Inter variable font is served locally from
`src/desk/static/InterVariable.woff2`, with its licence in `Inter-LICENSE.txt`.
It comes from the [official Inter repository](https://github.com/rsms/inter).
`font-optical-sizing: auto` adapts the glyphs to the size;
`font-synthesis: none` preserves the real 400, 500 and 600 weights.
Inter brings the rendering close to the reference; the JPEG alone does not
allow identifying the original font with certainty.

| Desktop use | Size | Weight |
| --- | --- | --- |
| Body text | 15 px | 400 |
| Metadata and forms | 13–15 px | 400 |
| Navigation | 19 px, 20 px active | 400, 500 active |
| Page title | 26 px | 600 |
| Card heading | 15 px | 400 |
| Indicator | 35 px | 400 |
| Indicator caption | 14 px | 400 |

Small screens rearrange the content rather than shrinking the whole
dashboard. Titles and domain text remain the job board's own.

The interface text is translated (French and English): pages mark their text
as `{{English text}}` and scripts call `t()`; see the Languages section of the
README. Layouts must leave room for the longer of the two languages.

## Icons

`shell.js` provides the shared SVGs: 24 × 24 grid, no fill, 1.6-unit stroke,
round caps and joins. The visible size is 17 px in indicators, 19 px in
controls and 20 px in the desktop navigation. Shapes keep inner margins and
follow the text colour. The document icon takes after the reference's Front
Desk one. Decorative SVGs are hidden from screen readers; their controls keep
an accessible label.

## Surfaces and adaptation

`design-system.css` centralises the shared tokens and components. The
background is `#f7f7f7`, the panel `#fafafa`, cards white, text `#252525`,
metadata `#777777` and borders `#e8e8e8`. The metrics gradient goes from
`#222222` to `#373737`; colour stays reserved for statuses.

The sidebar and the top bar structure the interface. The main panel reaches
the right and bottom edges of the screen. Below 1000 px, the navigation
becomes a drawer. On mobile, content stays edge to edge.

On desktop, titles, icons and spacing are slightly reduced (about 6 to 8 %) to
keep more content visible. The top bar is 92 px high and the sidebar stays
capped at 304 px. Touch dimensions and mobile typography are not reduced.

From 1600 px wide with a ratio of at least 2:1, the sidebar goes to 280 px,
the top bar to 88 px, the title to 25 px and indicators to 34 px. This
adaptation suits 2560 × 1080 and 3440 × 1440 screens in particular. It uses
the components' dimensions, without CSS zoom or a global transform of the
interface.

`tests/design_system_browser.py` checks the domain interactions, local font
loading, the absence of overflow and viewport occupancy at 390, 768, 1024,
1440, 1920, 2560 and 3440 px.
