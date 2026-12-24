## Summary

<!-- Describe what this PR changes and why. -->

## Related Issue

<!-- Link any related issue, e.g., Fixes #12 -->

## Checklist

- [ ] Zero third-party Python dependencies added (`python_dependencies: []` preserved)
- [ ] Strictly offline (no network, LLM, subprocess, or self-updating code)
- [ ] Prime Agent sources remain read-only; credential files/secrets remain excluded
- [ ] Added or updated unit tests in `tests/`
- [ ] `python3 -m unittest discover -s tests -v` passes locally
- [ ] Updated `SCHEMA_COMPAT.md` / `README.md` if behavior or schema support changed
