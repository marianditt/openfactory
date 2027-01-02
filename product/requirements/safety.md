# Safety and evidence

### AC-10 The record cannot be changed

- **State:** proven
- **Given** a finished step
- **When** anything tries to change or delete it
- **Then** the change is refused

### AC-11 Only a usable answer counts

- **State:** proven
- **Given** an agent's answer that is incomplete, unknown or not meant for its role
- **When** the factory reads it
- **Then** the step fails

### AC-12 An answer cannot point elsewhere

- **State:** proven
- **Given** an agent that leaves a link to another file as its answer
- **When** the factory reads it
- **Then** the file is not read and the step fails

### AC-13 Agents cannot influence Git on the host

- **State:** proven
- **Given** work that contains a nested Git repository
- **When** the factory saves it
- **Then** the work is refused

### AC-14 Workflows are off limits

- **State:** proven
- **Given** a change to a file that GitHub runs with the repository's secrets
- **When** the change is checked
- **Then** it is rejected before it leaves the machine

### AC-15 A run is published as one commit

- **State:** proven
- **Given** a run with several saved attempts
- **When** it is published, even twice
- **Then** its branch has exactly one new commit with the final result

### AC-16 Changed quality checks are pointed out

- **State:** proven
- **Given** a change to the files that define the checks
- **When** the pull request is written
- **Then** it lists these files

### AC-17 Agents cannot use the factory

- **State:** proven
- **Given** the address that the factory opens for the phone
- **When** anything outside the Tailscale network connects, such as an agent's container
- **Then** the connection is closed
