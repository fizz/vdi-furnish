# vdi-furnish

Move-in-ready cloud desktops for developers who work with regulated data.

Furnished with Ansible over AWS Systems Manager. No SSH, no WinRM port and no shared keys.

| Playbook | Sets up |
| --- | --- |
| `windows/furnish.yml` | A Windows Server desktop: Docker Desktop, Git, the AWS CLI, an idle stop and, if you want it, Tailscale or Headscale |
| `linux/furnish.yml` | An Amazon Linux 2023 or Ubuntu 24.04 workspace: Docker, a data volume, accounts with passwordless sudo, SSH turned off, command-line tools, instant tab completion for the AWS CLI, performance history, an idle stop and, if you want it, Tailscale or Headscale |

To create the instance, its network and its IAM role, use any tool you like.
[terraform-aws-dcv-vdi](https://github.com/fizz/terraform-aws-dcv-vdi) does it for Windows
desktops with Amazon DCV.

## Requirements

- Ansible, `boto3` 1.42.67 or newer and the AWS Session Manager plugin on your computer.
- An instance that Systems Manager can reach.
- For Linux, one empty EBS volume besides the root disk. It becomes `/srv/data`. If there is more
  than one, set `data_volume_bytes` to the exact size of the right one. A disk with anything on it
  is never formatted.
- For Docker Desktop on Windows, an instance type with nested virtualization, and the
  `VirtualMachinePlatform` and `Microsoft-Windows-Subsystem-Linux` Windows features.

## Usage

Set the instance's `Name` tag and Region in `windows/inventory.aws_ec2.yml` or
`linux/inventory.aws_ec2.yml`. Then create the buckets, once for each account and Region:

```bash
export AWS_PROFILE=<profile> AWS_REGION=<region> AWS_DEFAULT_REGION=<region>
ansible-playbook buckets.yml
```

Then run the playbook:

```bash
ansible-galaxy collection install -r windows/requirements.yml
ansible-playbook -i windows/inventory.aws_ec2.yml windows/furnish.yml
```

On macOS, set these first, or Ansible's workers can crash:

```bash
export OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES no_proxy='*'
```

The settings are variables at the top of each playbook. You can run a playbook again on the
same machine.

## Signing in

- Linux: open a Session Manager session and run `sudo -iu alice`. Or let
  [Run As](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-preferences-run-as.html)
  open your sessions as `alice`. Add `alice` to `workspace_users` first.

## S3 buckets

| Bucket | Contents |
| --- | --- |
| `vdi-furnish-transfer-<account id>-<region>-an` | Files on their way to and from the instance. They expire after one day. |
| `vdi-furnish-installers-<account id>-<region>-an` | Installers for Amazon Linux 2023. Only your computer or CI writes to it. |

AWS reserves names with the ending `-<account id>-<region>-an` for your account, so no other account
can take them. Bahrain (`me-south-1`) and the UAE (`me-central-1`) do not have this, so the
playbooks stop there.

`buckets.yml` blocks public access, turns ACLs off and turns encryption on. If a bucket already
uses a KMS key, it stays. Nothing deletes a bucket.

Your credentials need these S3 permissions. The instance needs no S3 permission: it uses
links that your computer makes.

| To | On | Permissions |
| --- | --- | --- |
| Create the buckets | both | `s3:CreateBucket`, `s3:ListBucket`, and Get and Put for `BucketPublicAccessBlock`, `BucketOwnershipControls`, `EncryptionConfiguration` and `LifecycleConfiguration` |
| Run a playbook | transfer | `s3:ListBucket`, `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` |
| Run `stock.yml` | installers | `s3:ListBucket`, `s3:GetObject`, `s3:PutObject` |
| Use `installers_from_s3` | installers | `s3:ListBucket`, `s3:GetObject` |

`stock.yml` also creates the installers bucket, or checks its settings. If a bucket uses a KMS key,
add `kms:GenerateDataKey` and `kms:Decrypt` on the key.

## Idle stop

Both playbooks install a check that runs every five minutes. It stops the instance when nobody
is connected and no work is running. If the check cannot tell, the instance stays on.

- Linux: a DCV client or an open Session Manager session counts as connected.

The check only writes to its log until you set `idle_stop_armed: true`. Set the command that
counts running work in `idle_stop_busy_check` (Windows) or `busy_check_cmd` (Linux).

## Windows programs

Programs come from their makers, at the versions in `windows/vars/installers.yml`. An installer
runs only if its SHA-256 matches and Windows trusts a signature from the named publisher.
Programs that are already installed stay as they are.

To change a version, change the version, link and checksum together. To choose the programs, set
`desktop_programs`.

## Linux command-line tools

`tools/mise.toml` lists the tools, and [mise](https://mise.jdx.dev) installs them for every
account from the links and checksums in `tools/mise.lock`. To add one, add a line with an exact
version and update the lock:

```bash
(cd tools && mise lock --platform linux-x64,linux-arm64,windows-x64)
```

## Linux installers from S3

This is for Amazon Linux 2023 only, not for Ubuntu or Windows. Copy the installers to S3 from a
computer that has internet access, or in CI:

```bash
ansible-playbook linux/stock.yml
```

For an Arm workspace, add `-e installer_processor=aarch64`. For a tailnet, add
`-e tailnet_enabled=true`. Then set `installers_from_s3: true` in `linux/furnish.yml`.

| From S3 | From Amazon's package repositories |
| --- | --- |
| Docker Compose, Docker Buildx, mise, the tools in `tools/mise.toml`, tab completion for the AWS CLI, Tailscale | Docker, Git, jq, bc, tmux, the performance recorders |

Each file is checked against its pinned SHA-256 before it goes into the bucket, and again on the
workspace. Your computer makes a link to each file that works for one hour, so the workspace needs
no permission on the bucket.

Run `stock.yml` again after you change a version.

### VPC endpoints for Amazon Linux

| Endpoint | Used for |
| --- | --- |
| `s3`, gateway type | The installers, Ansible's file transfer and Amazon's package repositories |
| `ssm` and `ssmmessages` | Systems Manager. In `ssm`, also the tailnet key. |
| `ec2messages` | Only an SSM agent older than 3.3.40.0 |
| `kms` | Only if Session Manager or the tailnet key uses a KMS key |

If the S3 endpoint has its own policy, allow the two buckets, and `s3:GetObject` on
`arn:aws:s3:::al2023-repos-<region>-de612dc2/*`, where Amazon keeps the packages. A tailnet also
needs a route to its login server.

## Linux performance history

| Recorder | Records | Every | Location |
| --- | --- | --- | --- |
| sysstat | CPU, memory, disk and network use | 1 minute | `/var/log/sysstat` on Ubuntu, `/var/log/sa` on Amazon Linux |
| atop | Each process | 1 minute | `/var/log/atop` |
| Pressure stall information | Time spent waiting for CPU, memory or IO | 10 seconds | `/var/log/psi/pressure.log` |
| journald | The system log | as it happens | `/var/log/journal`, 2 GB at most |

The data stays on the machine for 28 days. The atop files need `sudo` to read, because command
lines can contain secrets.

```yaml
telemetry_enabled: false            # no recorders
telemetry_psi_enabled: false        # no pressure recorder
telemetry_history_days: 14
telemetry_interval_seconds: 300
telemetry_journal_max: 500M
```

To stop recorders that are already running, set `telemetry_enabled: false` and run:

```bash
sudo systemctl disable --now sysstat-collect.timer sysstat-summary.timer sysstat \
  atop atop-rotate.timer atopacct psi-record.timer
```

`telemetry_profiling_enabled: true` also installs perf, bpftrace and the bcc tools. It sets
`kernel.perf_event_paranoid=1` and `kernel.kptr_restrict=0`, which let every account sample the
kernel and see its addresses. To undo that, delete `/etc/sysctl.d/60-telemetry-perf.conf` and
reboot.

## DCV certificates on Linux

On Ubuntu 24.04 or newer, the Linux playbook can give a DCV server a Let's Encrypt certificate.
It uses a Route 53 DNS challenge, so the desktop can stay private.

```yaml
dcv_certificate_enabled: true
dcv_certificate_hostname: desktop.example.com
dcv_certificate_email: ops@example.com
dcv_certificate_route53_zone_id: Z0123456789ABCDEFGHIJ
dcv_certificate_acme_role_arn: arn:aws:iam::123456789012:role/dns-challenge
dcv_certificate_aws_region: us-east-1
```

The role needs read access to the zone, and permission to change only the TXT record
`_acme-challenge.<hostname>`. Certbot renews the certificate with the same role.

To use only this part in your own playbook, install the repository as an Ansible role.

## Tests

```bash
python -m unittest discover -s conformance/tests -v
```

The tests check the idle stop, the installer checks, the Windows certificate script, the
telemetry settings and the command-line tools. Some need PowerShell, Ansible or Docker, and are
skipped without them. [conformance](conformance/README.md) also checks the playbooks against a
list of requirements.

## Troubleshooting

See [docs/troubleshooting.md](docs/troubleshooting.md).

## License

[MIT](LICENSE)
