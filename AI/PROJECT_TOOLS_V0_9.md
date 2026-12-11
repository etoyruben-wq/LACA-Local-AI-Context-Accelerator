# LACA Project Tools v0.9.0

## Advanced code analyzer

```bat
py AI\run.py analyze-code .
```

Reports Python imports, functions, classes, lines, and approximate branch complexity.

## Metrics

```bat
py AI\run.py metrics .
```

Reports LOC, files, functions, classes, and complexity.

## Task prioritizer

```bat
py AI\run.py prioritize .
```

Ranks files by TODO/FIXME markers, inbound dependencies, and module size.

## Context optimizer

```bat
py AI\run.py optimize-context notes.txt --max-chars 4000
```

Produces an extractive compact context. It does not guarantee semantic completeness.

## State merger

```bat
py AI\run.py merge-state base.json branch_a.json branch_b.json --strategy latest
```

Supported strategies:

- `latest`
- `preserve`
- `list`

Conflicts are always reported.

## Project Guard v2

```bat
py AI\run.py guard-v2 .
```

Checks required structure, oversized files, and unsafe default patterns.

## Manifest and changelog

```bat
py AI\run.py manifest . --output manifest.json
py AI\run.py changelog old.json new.json --output CHANGELOG_GENERATED.md
```
