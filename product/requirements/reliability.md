# Reliability

### AC-1 Every run ends

- **State:** proven
- **Given** agents that succeed, reject, ask, crash and hang at random
- **When** a run is started
- **Then** it ends as done, waiting or failed within a fixed number of steps

### AC-2 A hanging step is stopped

- **State:** proven
- **Given** an agent that never finishes and ignores the order to stop
- **When** the time limit passes
- **Then** the step is recorded as failed and the run goes on

### AC-3 A broken step is repeated, but not forever

- **State:** proven
- **Given** an agent that always crashes
- **When** it has crashed three times
- **Then** the run stops and names the step that could not be completed

### AC-4 A restart continues the work

- **State:** proven
- **Given** a factory that was stopped during a step
- **When** it starts again
- **Then** it repeats that step and keeps the finished ones

### AC-5 A waiting run does not block others

- **State:** proven
- **Given** a run that waits for the Product Owner
- **When** another run is queued
- **Then** the other run is completed

### AC-6 A run can be cancelled

- **State:** proven
- **Given** a run whose agent is working
- **When** the Product Owner cancels it
- **Then** the agent is stopped and the run stays cancelled

### AC-7 Rejected work is repaired, but not forever

- **State:** proven
- **Given** a reviewer that always rejects
- **When** the third attempt is rejected
- **Then** the run stops, and a note from the Product Owner lets it continue

### AC-8 A broken step does not cost finished work

- **State:** proven
- **Given** a run that stopped because its review could not be completed
- **When** the Product Owner lets it continue
- **Then** it goes on with the review and keeps the plan and the change

### AC-9 A request becomes a reviewed pull request

- **State:** proven
- **Given** a request whose first result is flawed
- **When** the crew works on it
- **Then** the review rejects the flaw, the crew repairs it, and a pull request shows the result
