# devservices

`devservices` is a CLI that brings a service's development dependencies up and down. It reads them from the `devservices/config.yml` file in your repository.

## Requirements

- Docker must be running. If it is not, `devservices` starts colima:
  - When `colima`, `limactl`, and `docker` are on `PATH`, such as the ones getsentry/setup installs, and `colima` is not devenv's, `devservices` starts colima itself.
  - Otherwise, when devenv is installed, `devservices` runs `devenv colima start`. devenv starts colima with its own flags.

  When the Docker context is `colima`, `devservices up` also checks that colima responds and that its containers reach the host, and restarts colima once if they do not. With devenv, `devenv colima start` runs that check and restart. With `--offline`, `devservices up` skips devenv's check, because the check pulls an image.
- If Docker Compose is missing or older than 2.29.7, `devservices` downloads a newer Compose into your Docker CLI plugins directory.
- Run `devservices` in the repository of the service. `devservices up` and `devservices toggle` record that repository, so later commands can name the service from anywhere. A service that devservices has not recorded is found only from its own repository.

## Install

1. Add `devservices` to your repository's `requirements.txt` and install it in your virtualenv:

   ```
   devservices==1.6.1
   ```

2. Add a `devservices/config.yml` file to your repository. See [Configuration](#configuration).
3. Run `devservices up`.

## Commands

If you omit `<service-name>`, `devservices` uses the `devservices/config.yml` file in the current directory. Run `devservices <command> --help` for every flag.

- `devservices up <service-name>`: Bring up a service and its dependencies. Use `--mode <mode>` to pick a mode other than `default`. Use `--offline` to use cached dependencies and images.
- `devservices down <service-name>`: Bring down a service and its dependencies.
- `devservices status <service-name>`: Show the status, containers, and ports of a running service and its dependencies. Use `--json` for [JSON output](#json-output).
- `devservices logs <service-name>`: Show logs for a running service.
- `devservices list-services` (alias `ls`): List running services. Use `--all` to include stopped services that devservices has recorded. Use `--json` for [JSON output](#json-output).
- `devservices list-dependencies <service-name>`: List a service's dependencies. Under each remote dependency, list the dependencies of the mode that the service uses, down to the last level. Remote configs that are not cached are downloaded first. Use `--offline` to use only cached remote configs; a remote dependency whose config is not cached is marked `(dependencies unknown: config not cached)`. Use `--json` for [JSON output](#json-output).
- `devservices toggle <service-name> [local|containerized]`: Switch a service's runtime between containerized and local.
- `devservices serve`: Run the `devserver` program from the current directory's `x-programs` block. Arguments after `serve` go to the devserver.
- `devservices foreground <program-name>`: Stop a background program and run it in the foreground for interactive debugging.
- `devservices reset <service-name>`: Remove the volumes of a Docker Compose service.
- `devservices purge <service-name>`: Remove all devservices state, cached dependencies, containers, and volumes. If you pass a service name, `purge` asks for confirmation and removes only that service.
- `devservices update`: Check for a newer devservices and print the command that upgrades it.

The global `-c <path>` flag (`--config`) loads a config file from another path. You cannot combine `-c` with a service name.

## JSON output

`status`, `list-services` (`ls`), and `list-dependencies` accept `--json`. With `--json`, the command prints one JSON document to stdout and nothing else. Messages, warnings, and errors go to stderr. Exit codes do not change: a command that fails exits 1 and prints nothing to stdout. `logs` prints text only.

Every key in a document is always present. A value that devservices does not know is `null`.

`list-dependencies --json` uses the dependency types of the config, and `status --json` names what runs. A `compose` dependency is a `container` node in `status --json`, and a `supervisor` dependency is a `process` node. `service` means the same in both.

### `devservices status --json`

The document is the status tree of the service. Each node has a `type`:

- `service`: `runtime` is `local` or `containerized`. `status` is `started`, `starting`, or `stopped`, or `null` for a containerized dependency, which devservices does not start standalone. `dependencies` lists the child nodes. It is `null` when the service is not running standalone (`status` is `stopped`, and the command exits 0), and for a local dependency that is starting, stopped, or has a config that devservices cannot load.
- `container`: a Docker Compose service. `container_name`, `status`, `health`, and `running_for` come from `docker compose ps`. When `docker compose ps` does not list the service, they are `null` and `ports` is empty.
- `process`: a supervisor program. `status` is the supervisor state in lowercase. `pid` is `null` when the program has no process. When supervisor does not know the program, `status`, `pid`, and `uptime_seconds` are `null`.

```json
{
  "name": "example-service",
  "type": "service",
  "runtime": "local",
  "status": "started",
  "dependencies": [
    {
      "name": "example-dependency-1",
      "type": "container",
      "container_name": "example-service-example-dependency-1-1",
      "status": "running",
      "health": "healthy",
      "running_for": "2 hours ago",
      "ports": [
        {
          "host_ip": "127.0.0.1",
          "host_port": 1234,
          "container_port": 1234,
          "protocol": "tcp"
        }
      ]
    },
    {
      "name": "example-worker",
      "type": "process",
      "status": "running",
      "pid": 12345,
      "uptime_seconds": 3600
    },
    {
      "name": "example-remote-dependency",
      "type": "service",
      "runtime": "containerized",
      "status": null,
      "dependencies": []
    }
  ]
}
```

### `devservices list-services --json`

`services` lists the same services as the text output: running services, or every known service with `--all`. `status` is `started`, `starting`, or `stopped`. `modes` lists the active modes and is empty for a stopped service. `repo_path` is `null` for a running service whose repository devservices does not know.

```json
{
  "services": [
    {
      "name": "example-service",
      "status": "started",
      "modes": ["default"],
      "repo_path": "/path/to/example-service"
    }
  ]
}
```

### `devservices list-dependencies --json`

`dependencies` lists every dependency in the service's config, in config order. `type` is `service` for a remote dependency, `compose` for a Docker Compose service, or `supervisor` for a program in `x-programs`. Each dependency has its own `dependencies` list: for a remote dependency, the dependencies of the mode that `remote.mode` names, in the order of its config; for other types, an empty list. With `--offline`, `dependencies` is `null` for a remote dependency whose config is not cached.

```json
{
  "service": "example-service",
  "dependencies": [
    {
      "name": "example-dependency-1",
      "type": "compose",
      "description": "Example dependency defined in the config file",
      "dependencies": []
    },
    {
      "name": "example-remote-dependency",
      "type": "service",
      "description": "Remote dependency defined in the `devservices` directory in the example-repository repo",
      "dependencies": [
        {
          "name": "example-repository-dependency",
          "type": "compose",
          "description": "Dependency defined in the example-repository config",
          "dependencies": []
        }
      ]
    }
  ]
}
```

## Containers

`devservices status` prints the container name of each Docker Compose dependency, including the dependencies of remote services such as `kafka`. `devservices status --json` reports it as `container_name`. To list the container names of a running service:

```sh
devservices status <service-name> --json | jq -r '.. | objects | select(.type == "container") | .container_name // empty'
```

- `devservices reset <compose-service>`, such as `devservices reset kafka`, brings down the running services that use the Compose service, then removes its containers and volumes.
- devservices has no command that stops one dependency. Running services can share a dependency, and `devservices down` stops a shared dependency only after no other running service uses it. To stop a container anyway, run `docker stop <container-name>`. Running services that use it cannot reach it until `devservices up` starts it again.

## Environment variables

- `GITHUB_TOKEN` or `GH_TOKEN`: Token for downloading remote dependencies from GitHub. Without one, `devservices` uses `gh auth token`, then falls back to rate-limited unauthenticated downloads.
- `DEVSERVICES_DISABLE_SENTRY=1`: Stop sending errors and traces to Sentry.

## Configuration

`devservices/config.yml` is a Docker Compose file with an `x-sentry-service-config` block and an optional `x-programs` block. Other files in the `devservices` directory are optional. You usually use them for volume mounts.

```yaml
# devservices settings:
# - version: Config file version. The only valid value is 0.1.
# - service_name: The name you pass to commands such as `devservices up <service-name>`.
# - dependencies: Each dependency accepts only `description` and `remote`.
#   - A dependency without `remote` must match a service in `services` or a program in `x-programs`.
#   - A dependency with `remote` is fetched from the `devservices` directory of that repository. Example: https://github.com/getsentry/snuba/blob/59a5258ccbb502827ebc1d3b1bf80c607a3301bf/devservices/config.yml#L8
#   - Remote dependencies must not form a cycle. A command that finds one prints the services in the cycle and exits with status 1.
# - modes: Each mode lists the dependencies it runs. A `default` mode is required.
# - healthcheck_timeout: Optional. Seconds to wait for all containers to become healthy. Defaults to 180.
x-sentry-service-config:
  version: 0.1
  service_name: example-service
  dependencies:
    example-dependency-1:
      description: Example dependency defined in the config file
    example-dependency-2:
      description: Example dependency defined in the config file
    example-remote-dependency:
      description: Remote dependency defined in the `devservices` directory in the example-repository repo
      remote:
        repo_name: example-repository
        branch: main
        repo_link: https://github.com/getsentry/example-repository.git
        mode: default # Optional. The remote dependency's mode. Defaults to `default`.
  modes:
    default: [example-dependency-1, example-remote-dependency]
    custom-mode: [example-dependency-1, example-dependency-2, example-remote-dependency]

# Programs that devservices runs with supervisor. List a program in `dependencies` to start and stop it with `devservices up` and `devservices down`.
# - `devservices foreground <program-name>` runs a program in the foreground.
# - `devservices serve` runs the program named `devserver`.
x-programs:
  devserver:
    # Required.
    command: "python manage.py run_server"
    # Optional: any supervisor program setting from https://supervisord.org/configuration.html#program-x-section-settings

  example-worker:
    command: "python manage.py worker"

# Standard Docker Compose services: https://docs.docker.com/reference/compose-file/services/
# - Publish ports on 127.0.0.1 only.
# - Put every service on the `devservices` network.
# - Add the `orchestrator=devservices` label. `devservices purge` and `devservices reset` find containers by this label.
# - Add a healthcheck. `devservices up` waits for containers to become healthy.
# - Use `volumes` to keep data between runs or to bind mount local files. Example: https://github.com/getsentry/snuba/blob/59a5258ccbb502827ebc1d3b1bf80c607a3301bf/devservices/config.yml#L44
services:
  example-dependency-1:
    image: ghcr.io/getsentry/example-dependency-1:1.0.0
    ulimits:
      nofile:
        soft: 262144
        hard: 262144
    healthcheck:
      test: wget -q -O - http://localhost:1234/health
      interval: 5s
      timeout: 5s
      retries: 3
    environment:
      EXAMPLE_ENV_VAR: example-value
    volumes:
      - example-dependency-1-data:/var/lib/example-dependency-1
    restart: unless-stopped
    # devservices requires the fields below.
    ports:
      - 127.0.0.1:1234:1234
    extra_hosts:
      host.docker.internal: host-gateway
    networks:
      - devservices
    labels:
      - orchestrator=devservices

  example-dependency-2:
    image: ghcr.io/getsentry/example-dependency-2:1.0.0
    command: ["devserver"]
    healthcheck:
      test: curl -f http://localhost:2345/health
      interval: 5s
      timeout: 5s
      retries: 3
    environment:
      EXAMPLE_ENV_VAR: example-value
    restart: unless-stopped
    # devservices requires the fields below.
    ports:
      - 127.0.0.1:2345:2345
    extra_hosts:
      host.docker.internal: host-gateway
    networks:
      - devservices
    labels:
      - orchestrator=devservices

# Standard Docker Compose volumes: https://docs.docker.com/reference/compose-file/volumes/
volumes:
  example-dependency-1-data:

# The external `devservices` network is required. `devservices up` creates it if it does not exist.
# Docker Compose networks reference: https://docs.docker.com/reference/compose-file/networks/
networks:
  devservices:
    name: devservices
    external: true
```

## Get help

Open an issue in [getsentry/devservices](https://github.com/getsentry/devservices/issues).

## License

See [LICENSE.md](LICENSE.md).
