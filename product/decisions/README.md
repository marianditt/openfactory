# Product decisions

| Date | Decision | Reason |
|---|---|---|
| 2027-01-01 | Rebuild from an empty repository; keep the old factory on `legacy` | It is a different product |
| 2027-01-01 | Three controls cannot be switched off ([specification](../specification.md#2-non-negotiable-controls)) | Without them, evidence is worthless |
| 2027-01-01 | Fix every problem at once, whatever its size | Deferred problems pile up |
| 2027-01-01 | Wait seven days for new dependency versions, except security fixes | Hijacked releases are often found within days |
| 2027-01-02 | No limit on work in progress | Refining only the next milestone already prevents stale work |
| 2027-01-02 | Build the thorough process first, fast tracks later | Quality comes before speed |
| 2027-01-02 | Design for phones first | The factory is mostly used on the go |
| 2027-01-02 | Issues are files in the repository | Static tools can check their links |
| 2027-01-02 | Every merge is a release, counted from 0.0.0 ([versioning](../../docs/architecture/decisions/0003-release-every-merge.md)) | Only checked versions reach the Product Owner |
| 2027-01-02 | Tests never use an AI, not even a free one | Usage limits must not decide whether the factory can be proven |
