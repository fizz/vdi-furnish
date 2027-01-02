# Load the AWS CLI's tab completion at the first Tab after `aws`, and not at sign-in.
_aws_completion_load() {
    # 124 tells bash to try again, now with the completion that the file registered.
    . /usr/local/share/bash-completion/completions/aws && return 124
}
complete -F _aws_completion_load aws
