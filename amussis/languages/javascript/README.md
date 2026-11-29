# JavaScript Language Plugin for Amussis

Provides JavaScript/JSX analysis via ESLint.

## Supported extensions

`.js`, `.jsx`, `.mjs`, `.cjs`

## Requirements

- Node.js with npm/npx available on `PATH`
- ESLint installed in the project: `npm install --save-dev eslint`

## Project detection

Activates on projects containing a `package.json` file.

## Usage

```bash
# Scan for issues
amussis scan --path <project>

# Auto-fix ESLint issues
amussis autofix --path <project>
```

Autofix is supported — ESLint's `--fix` flag is used via `amussis autofix` to apply safe automatic corrections.

## Exclusions

The following directories are excluded from analysis:

- `node_modules`
- `dist`
- `build`
- `.next`
- `coverage`
