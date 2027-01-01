# Troubleshooting

## Ansible over Systems Manager

| Problem | Cause | Fix |
| --- | --- | --- |
| "worker found in a dead state" on macOS | Ansible's workers crash when they fork | Set `OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES` and `no_proxy='*'`. The exit code can still be 0, so check for `PLAY RECAP`. |
| "Broken pipe" during a long install | The session timeout is too short | Set `ansible_aws_ssm_timeout: 3600` in the inventory. |
| An S3 error during file transfer | The credentials on your computer cannot use the transfer bucket or its KMS key. The instance needs no S3 permission. | Allow `s3:ListBucket`, `s3:GetObject`, `s3:PutObject` and `s3:DeleteObject`. With a KMS key, also allow `kms:GenerateDataKey` and `kms:Decrypt`. |
| Run Command reports a failure after a long install that worked | The install outlasted the agent's connection to its worker | Start the install from a scheduled task and check for its result. |
| Output stops at 24,000 characters | `get-command-invocation` shortens it | Write the output to S3. |

## Windows

| Problem | Cause | Fix |
| --- | --- | --- |
| `win_reboot` reports a timeout, but the machine rebooted | The reboot closed the session | Wait until the machine accepts commands again. The playbook does this. |
| MSI error 1603 | Often, the same version is already installed | Check for the program before you install it. |
| `winget` fails | It does not run as SYSTEM, which Systems Manager uses | Use the maker's installer. |
| Git's installer exits with code 4 | It can fail as SYSTEM | Use the portable build. The playbook does this. |
| A new program is not found | The SSM agent still has the old `PATH` | Read the machine's `PATH` from the registry. |
| A `netsh` port proxy does not listen | The IP Helper service is stopped | Start `iphlpsvc`. |
| `WSL_E_LOCAL_SYSTEM_NOT_SUPPORTED` | WSL does not run as SYSTEM | Set `idle_stop_user` to the user who signs in. |
| A search of `wsl.exe` output finds nothing | The output is UTF-16 | Remove the null characters first. |
| A scheduled task splits its arguments in the wrong place | Windows does not treat single quotes as quotes | Use double quotes, and write `\"` inside a value. |
| DCV does not use the new certificate | DCV reads it from a fixed folder | Copy the full chain to `dcv.pem` and the key to `dcv.key` in `C:\Windows\System32\config\systemprofile\AppData\Local\NICE\dcv\`, then restart `dcvserver`. |
| win-acme cannot use Route 53 | The Route 53 plugin is a separate download | Put the plugin next to `wacs.exe`. |
| The instance cannot hibernate | Nested virtualization is on | Stop the instance instead. |

## Linux

| Problem | Cause | Fix |
| --- | --- | --- |
| `docker compose` is missing on Amazon Linux 2023 | The distribution has no Compose or Buildx package | The playbook installs both from their GitHub releases. |
| Installing `curl` fails on Amazon Linux 2023 | It conflicts with `curl-minimal` | Use `curl-minimal`, which is already installed. |
| A package install waits or fails on a lock | Another program, such as Amazon Inspector, is using the package manager | Wait. The playbook waits up to ten minutes and tries three times. Do not delete the lock files. |
| "No empty disk for the data volume" | The message lists each disk and why it was not used | Attach an empty EBS volume. For a disk that is not EBS, set `data_volume_bytes` to its exact size. |
| "More than one empty disk" | The playbook does not guess | Set `data_volume_bytes` to the exact size of the right disk, or detach the other one. |

## S3 buckets and installers

| Problem | Cause | Fix |
| --- | --- | --- |
| "Your credentials cannot use" a bucket | They are for another account, or may not read the bucket | Use credentials for the workspace's account and allow `s3:ListBucket`. |
| "does not exist. Run buckets.yml first." | The buckets are missing in this account or Region | Set `AWS_REGION` to the workspace's Region and run `buckets.yml`. |
| An installer "is not in" the bucket | The bucket does not have this version, or not for this processor | Run `stock.yml` again. For Arm, add `-e installer_processor=aarch64`. |
| A checksum does not match | The file is not the one that was pinned | Do not change the checksum to make it pass. Delete the object and run `stock.yml` again. |
| A link gives error 403 | The link or the credentials that made it have expired | Sign in again and run `furnish.yml` again. |
| A download from S3 times out | The subnet has no route to S3 | Add an S3 gateway endpoint in the workspace's Region. |

## Tailscale and Headscale

| Problem | Cause | Fix |
| --- | --- | --- |
| "can't change --login-server without --force-reauth" | The URL is spelled differently from the first time | Use the same spelling. |
| The machine joins as `name-1` | An old machine still has the name | Delete the old machine first. |
| The machine loses its own network after it joins | It accepts a route to the network that it is in | Do not use `--accept-routes` on that machine. |

## Idle stop

| Problem | Cause | Fix |
| --- | --- | --- |
| The instance never stops | The idle stop is not armed, or it counts something as work | Read the log: `journalctl -t idle-stop` on Linux, `C:\ProgramData\vdi-furnish\logs` on Windows. |
| A stopped WSL distribution keeps starting | A command that uses `wsl -d` starts it | Check `wsl -l --running` first. The playbook's script does this. |
| A stopped instance does not start when someone connects | Nothing on a stopped instance can answer | Start it from outside, for example with a small web page that calls `ec2:StartInstances`. |
