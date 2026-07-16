# Use a modular monolith for online domain capabilities

Build the initial system as a Python modular monolith with deep domain-module interfaces and separately runnable API, worker, publisher, projection, and batch processes. This preserves explicit boundaries and independent workloads without paying the operational and transactional cost of premature microservices; modules can be extracted later when measured scaling or ownership needs justify it.
