# Veltrix Core Package (`packages/core`)

## Responsibility
Provides shared domain primitives, base value objects, networking security constraints, and foundational error definitions across the Veltrix platform.

## Milestone Assignment
- **Primary Milestone:** MS-02 (Cryptographic Keystore & Tenant Security Isolation)
- **Status in MS-01:** Scaffolded boundary only. No business logic implemented in MS-01.

## Architecture Boundary
- Zero direct dependency on external cloud services or databases.
- Consumed by `daemon`, `storage`, `security`, and domain engines.
