# Settings visual guide

Use this guide for every Munshi Settings page, including new sections and developer pages. It is the default for new work and a target for existing pages when they are edited. Ask before making a deliberate visual change that conflicts with the user's reference or established preferences.

## Spacing and hierarchy

- Use the shared logical-pixel values in `src/desktop_agent/ui/design_tokens.py` for common spacing, typography, corner radii and control sizes. Apply UI zoom in the widget consuming a token. Group reusable component-specific measurements in the same file so additional instances use the same values.

- Give each page one clear title. Group related settings under short, muted, bold section headings, such as Cursor, Companion and Movement.
- Use a regular gap of **16 logical pixels** between setting rows within a section. Measure the visible gap between rows, not just layout padding.
- Leave **at least 48 logical pixels** between the bottom of one section's content and the next section heading. This is **3 times the regular row gap**. Do not count invisible margins twice or let neighboring layouts collapse the space. Use a shared spacing constant so the rule holds across pages.
- Leave 16 logical pixels between a section heading and its first row. Keep the section heading aligned with the labels below it. Leave no stray text indentation.
- Keep a label and its supporting description together, with approximately 4 logical pixels between them. Their relationship should be visibly closer than the gap between rows.
- Keep page padding and sidebar spacing consistent with the existing design. Make content scroll rather than compress section spacing on a small window.
- Avoid dividers between sections unless the user specifically asks for them. Use whitespace to show grouping.

## Settings rows and controls

- Use a consistent left edge for headings, labels, descriptions, and content placed below a heading. Align controls in a consistent right-hand column when space permits.
- Put long or multiline information, such as API usage, **below its title and subtitle**, left aligned. Do not squeeze it into the control column.
- Give dropdowns and buttons enough width, padding and line height to remain legible. Keep long selected values readable; do not solve crowding by shrinking text.
- When space is narrow, stack a control beneath its label instead of overlapping, clipping or squeezing either column. Keep the hierarchy and section gaps intact.
- Reserve space for inline status and validation messages, or place them so showing a message does not unexpectedly move unrelated controls. Avoid unnecessary wrapping.
- Keep related actions near their settings. A destructive icon must be recognizable, accessible by keyboard, and have a tooltip and accessible name that describe exactly what it affects.

## Type, color and surfaces

- Use the shared light and dark color tokens in `src/desktop_agent/ui/theme.py` for new or changed UI. Add a named token there when a distinct color is needed, rather than embedding theme colors in widgets.
- Use the shared brand blue for enabled toggle switches, including their hover state.

- Use the existing system-aware light and dark themes and established control styles. Follow the user's approved reference for text size, weight, contrast, rounded corners, and muted colors.
- Make page titles strongest, section headings muted and bold, setting labels readable at regular weight, and descriptions quieter than labels. Do not make the hierarchy rely on color alone.
- Keep the main area darker than the sidebar in dark mode. Preserve the existing backdrop and transparency choices. Do not introduce gradients, blue hover tints, cards, or new accent colors without the user's request.
- Show unavailable options as disabled and visibly muted. Use red for destructive actions and inline errors, with sufficient contrast in both themes.

## Verification before calling the work done

1. Review every changed page at the normal window size and at a narrower width. Check that the **48 px section gap** remains visibly larger than row gaps and that nothing clips or overlaps.
2. Check both light and dark themes, including hover, selected, disabled, focus, and inline error states for changed controls.
3. Check scrolling and long model names. Confirm titles, descriptions, controls, and multiline content align as specified.
4. Verify that status updates and validation do not cause disruptive layout shifts. Check keyboard navigation and accessible names for icon-only actions.
5. Compare the actual running window or a faithful screenshot with the reference. Report if visual verification was not possible; do not claim a one-to-one match without checking.
