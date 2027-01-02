# Conformance checks

These checks read the source of a repository, or a saved Terraform plan, and report whether it
meets a list of requirements. They do not connect to a machine or to AWS. The runner needs only
Python.

```sh
python conformance/run.py --profile conformance/profiles/vdi-furnish.json --root furnish=.
```

`capabilities.json` lists the requirements. A profile chooses some of them and says how to check
each one.

| Check | Passes when |
| --- | --- |
| `exists` | the file exists |
| `contains` | the file matches a regular expression |
| `not_contains` | the file does not match it |
| `source_contains` | a file in a set of files matches it |
| `json_equals` | a value in a JSON file equals the expected value |

In a regular expression, `^` and `$` match at each line. A missing file or invalid JSON fails the
check. An unknown root or capability stops the run with exit code 2.

## Your own profile

Keep the profile in the repository that it checks, and name that repository as a root:

```sh
python /path/to/vdi-furnish/conformance/run.py \
  --profile conformance/profile.json \
  --root project=.
```

## Tests

From the top of this repository:

```sh
python -m unittest discover -s conformance/tests -v
```

Tests that need `pwsh`, `ansible-playbook` or Docker are skipped when it is missing.

`test_linux_installers_from_s3.py` can also furnish an Amazon Linux container that has no network.
Run it with the Python that Ansible uses, and give it two things:

- `INSTALLER_TEST_IMAGE`: an `amazonlinux:2023` image that already has docker, git, jq, bc, tmux,
  awscli-2, bash-completion, iptables and iproute, with its package repositories disabled and a
  `systemctl` that reports every service as running.
- `TOOL_FILES`: a folder with every file that `stock.yml` downloads, for the image's processor and
  with the tailnet on.

`test_linux_data_disk.py` runs in the images named in `DISK_TEST_IMAGES`, separated by spaces. Each
one needs `python3`, `util-linux`, `sfdisk`, `e2fsprogs` and `xfsprogs`. The containers are privileged,
because they make loop devices.

`test_linux_ssh_off.py` runs in the images named in `SSH_TEST_IMAGES`, separated by spaces. Each one
needs `python3`, `ss` and an SSH server, and must start systemd. The containers are privileged.

`test_linux_aws_completion.py` presses Tab in the images named in `COMPLETION_TEST_IMAGES`, separated
by spaces. Each one needs `python3`, `bash-completion` and the AWS CLI version that the playbook
expects. `COMPLETION_FILES` is a folder with each completion file at `<version>/<file>`.

`test_windows_aws_completion.py` presses Tab in the image named in `GIT_BASH_TEST_IMAGE`, which
needs bash 5. The test removes what loads the bash-completion package, because Git Bash has no such
package.

`test_linux_sudo.py` runs in the images named in `SUDO_TEST_IMAGES`, separated by spaces. Each one
needs `python3`, `sudo` and a `docker` group.
