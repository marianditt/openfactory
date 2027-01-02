# Cockpit

### AC-20 Nobody reviews their own work

- **State:** proven
- **Given** a new request
- **When** the same model is chosen as lead and as builder
- **Then** the request is refused with the reason

### AC-21 The Product Owner answers a question

- **State:** proven
- **Given** a run that waits with a question
- **When** the Product Owner sends an answer
- **Then** the crew plans again with that answer

### AC-22 Other websites cannot use the factory

- **State:** proven
- **Given** a request that another website could send
- **When** it reaches the factory
- **Then** it is refused

### AC-23 The reason of a failure is visible

- **State:** proven
- **Given** an agent program that gives up, for example because a usage limit is reached
- **When** its step fails
- **Then** the step shows the reason that the program gave

### AC-30 Accept a finished change

- **State:** planned
- **Given** a finished run whose checks also passed on GitHub
- **When** the Product Owner accepts it
- **Then** the change becomes part of the product and the run shows that it was accepted

### AC-31 Refuse a change that no longer fits

- **State:** planned
- **Given** a finished run that conflicts with a newer version of the product
- **When** the Product Owner accepts it
- **Then** nothing changes, and the crew can be asked to bring it up to date
