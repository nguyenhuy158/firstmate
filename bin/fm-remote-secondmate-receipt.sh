#!/usr/bin/env bash
set -eu

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_HOME=${FM_HOME:?FM_HOME is required}
CONTROL_STATE="$TARGET_HOME/state/parent-route"
RECEIPT_ID_PATTERN='^[a-f0-9]{16}$'
RECEIPT_ARGS=2

die() { printf 'error: %s\n' "$1" >&2; exit 1; }
# shellcheck source=bin/fm-remote-secondmate-home-lib.sh
. "$SCRIPT_DIR/fm-remote-secondmate-home-lib.sh"
# shellcheck source=bin/fm-marker-lib.sh
. "$SCRIPT_DIR/fm-marker-lib.sh"
# shellcheck source=bin/fm-task-inbox-read-lib.sh
. "$SCRIPT_DIR/fm-task-inbox-read-lib.sh"

[ "$#" -eq "$RECEIPT_ARGS" ] || die "expected secondmate and delivery ids"
validate_id "$1"
validate_home "$1"
[[ $2 =~ $RECEIPT_ID_PATTERN ]] || die "invalid delivery id"
inbox=$(fm_task_inbox_dir "$CONTROL_STATE" "$1")
handled=$(fm_task_inbox_handled_dir "$CONTROL_STATE" "$1")
marker="${FM_FROMFIRST_MARK}delivery=$2 "
for directory in "$TARGET_HOME/state" "$CONTROL_STATE" "$inbox" "$handled"; do
  [ ! -L "$directory" ] || die "unsafe receipt directory"
done

exec perl -MFcntl=O_RDONLY,O_NOFOLLOW,O_NONBLOCK -e '
  use strict;
  use warnings;
  use constant PREFIX_BYTES => 512;
  use constant DELIVERY_HEADER => "delivery=fire-and-forget";
  use constant BODY_SEPARATOR => "\n--\n";
  my ($marker, $inbox, $handled) = @ARGV;
  for my $directory ($inbox, $handled) {
    unless (lstat $directory) {
      next if $!{ENOENT};
      die "cannot inspect receipt directory\n";
    }
    die "invalid receipt directory\n" unless -d _;
    my $records;
    unless (opendir $records, $directory) {
      next if $!{ENOENT};
      die "receipt directory is unreadable\n";
    }
    while (1) {
      $! = 0;
      my $name = readdir $records;
      unless (defined $name) {
        die "cannot list receipts\n" if $!;
        last;
      }
      next unless $name =~ /\A[0-9]+\.msg\z/;
      my $path = "$directory/$name";
      unless (lstat $path) {
        next if $!{ENOENT};
        die "cannot inspect receipt\n";
      }
      next unless -f _;
      my $record;
      unless (sysopen $record, $path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK) {
        next if $!{ENOENT};
        die "cannot open receipt\n";
      }
      my $prefix = "";
      while (length($prefix) < PREFIX_BYTES) {
        my $count = sysread $record, $prefix, PREFIX_BYTES - length($prefix), length($prefix);
        die "cannot read receipt\n" unless defined $count;
        last unless $count;
      }
      my $separator = index($prefix, BODY_SEPARATOR);
      next if $separator < 0;
      my $body = $separator + length(BODY_SEPARATOR);
      next unless substr($prefix, $body, length($marker)) eq $marker;
      next unless grep { $_ eq DELIVERY_HEADER } split /\n/, substr($prefix, 0, $separator);
      print $directory eq $inbox ? "mailbox\n" : "acknowledged\n";
      exit;
    }
  }
  print "unknown\n";
' -- "$marker" "$inbox" "$handled"
