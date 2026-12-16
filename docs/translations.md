# Translating Munshi

Munshi uses Qt's translation framework with UTF-8 JSON catalogs in
`src/desktop_agent/locales`. English is the fallback for missing or empty
translations. UI language is independent of the language used in a request.

## Send a JSON file to a translator

1. Update the English catalog after UI changes: `python scripts/i18n_catalog.py extract`.
2. Create a copy to translate, for example:
   `python scripts/i18n_catalog.py template --name Deutsch --output de.json`.
3. Ask the translator to translate the **values**, leaving the keys unchanged.
   They should leave placeholders such as `{product_name}` and `{count}` intact.
   The `__language_name__` value is the language name displayed in the selector.
4. Save the returned file as `%LOCALAPPDATA%\munshi\translations\de.json` (UTF-8).
   Create the `translations` folder if necessary. File names use language codes
   such as `de` or `pt-BR`. This also works with the installed application.
5. In Munshi, choose **File > Language > Reload translations**. The language
   appears in that menu and in **Settings > Preferences > Language**. No Python
   changes, rebuilding, or app restart are required. A user catalog overrides
   the bundled catalog for the same language. Missing entries fall back to the
   bundled translation, then English. Invalid placeholders fall back as well.

## CSV workflow

Export columns `key`, `source` and `translation`:

```
python scripts/i18n_catalog.py export-csv --language fr --output french.csv
```

The translator edits only the `translation` column. Import the returned file:

```
python scripts/i18n_catalog.py import-csv --language fr --name Français --input french.csv
```

The importer checks placeholders and writes `fr.json` in the catalog directory.
Run `python scripts/i18n_catalog.py audit --language fr` to list missing entries
and placeholder errors. An English value left in a translated file is treated
as present, so it still needs human review. Some identical terms, such as brand
names, are correct in more than one language.

Extraction covers marked translation calls and common Qt UI constructors. It
cannot infer every dynamically assembled string or text loaded by another
component. Check the running app and use the audit output when adding or
reviewing a language. Do not put model names, API keys, user messages, or other
user data in a translation catalog.
