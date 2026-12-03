# Writing style guide

This guide covers prose in `docs/` and the README files. It describes how those
documents are written today. Vale checks most of it; see
[Checking your writing](#checking-your-writing).

## Voice

Write clear, direct British English for a technically literate audience.

- Contractions such as *don't* are acceptable where they read naturally. Do not
  force them.
- Avoid the first person. Say what the bridge, a client or the reader does.
- Prefer the active voice. Use the passive where it communicates better, such
  as when the actor is unknown or unimportant.
- Describe behaviour in the present tense, not the future tense.
- Use familiar technical terms and acronyms such as SSE, IPC and WAV without
  expanding them. Explain a term only when the reader is unlikely to know it.
- Latin abbreviations such as e.g. and i.e. are acceptable.

## Spelling

Use British spelling with *-ise* endings in prose: *behaviour*, *colour*,
*initialise*, *serialise*.

Use American spelling for programmatic identifiers:

- Class, function, method and variable names.
- API endpoints and resource names.
- JSON properties and schema fields.
- Configuration keys and command-line options.

When prose refers to an identifier, keep its exact spelling and format it as
inline code: `behavior`, `color`, `initialize`. Vale does not check inline code
or code blocks.

Keep the spelling of existing identifiers, external APIs, official names and
quoted material. Do not rename a public identifier only to change its regional
spelling: the operation state `cancelled` stays as it is.

Code comments and docstrings are not linted. Keep the spelling already used in
the file.

## Punctuation and formatting

- Use sentence case for headings, keeping the capitals of proper names and
  acronyms.
- Omit the serial comma: *sensors, joints and motion*. Where a list is
  ambiguous without it, reword the sentence or separate the items with
  semicolons.
- Do not use em dashes. Use a comma, a colon, parentheses or a new sentence.
- Semicolons are acceptable.
- Start the text after a colon in lower case unless it is a proper name.
- Write dates in prose day first: 3 December 2026. ISO 8601 dates are
  acceptable in filenames, metadata and other technical contexts.
- Format literal values, commands, paths and identifiers as inline code, not
  in quotation marks.
- Put a full stop or comma outside a closing quotation mark unless it belongs
  to the quoted text: a sentence ends *".* and not *."*

## Names and terms

Write product and project names as their owners do: NAO, NAOqi, NAO6, NAOv5,
FFmpeg.

Names and technical terms that the spelling check does not know go in
`styles/config/vocabularies/NaoBridge/accept.txt`. Add a term only when it is
spelled correctly; a misspelling is fixed in the prose.

## Editing existing text

Preserve literal code, quotations, identifiers and official product names.
Leave the line breaks of a paragraph alone when changing one word.

## Checking your writing

Install [Vale](https://vale.sh), then run it from the repository root:

```sh
vale sync
vale docs README.md clients/*/README.md contracts/README.md \
     examples/*/README.md server/packaging/README.md
```

Vale reports three levels:

- **Errors:** spelling, em dashes and the casing of accepted names. Fix them.
- **Warnings:** the serial comma, the first person, the future tense and the
  word list from the Google package. Fix them unless the fix makes the
  sentence less clear.
- **Suggestions:** the passive voice, parentheses and time-based words. Treat
  them as advice.

Prefer clarity over mechanical compliance. The rules and the reason for each
override are in `.vale.ini`.

The pull request check is advisory. It reports warnings and errors on the
lines a pull request adds and never fails.
