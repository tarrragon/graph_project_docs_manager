// ignore: unused_import
import 'package:intl/intl.dart' as intl;

import 'app_localizations.dart';

// ignore_for_file: type=lint

/// The translations for English (`en`).
class AppLocalizationsEn extends AppLocalizations {
  AppLocalizationsEn([String locale = 'en']) : super(locale);

  @override
  String get appTitle => 'Docs Flow';

  @override
  String get chooseWorkspaceFolder => 'Choose Workspace Folder';

  @override
  String get folderAccessRationale =>
      'Pick a folder for the app to read and edit documents in. This permission is remembered, so you won\'t need to select it again.';

  @override
  String workspaceUnavailable(String reason) {
    return 'Cannot access the previous folder: $reason';
  }

  @override
  String folderUnavailableMessage(String reason) {
    return 'Folder unavailable: $reason';
  }

  @override
  String get workspaceNotRemembered =>
      'Selected, but you will need to choose again next time';

  @override
  String get chooseFolderUnavailableMessage =>
      'Could not open the folder picker; the app may not be installed correctly';

  @override
  String get domainLoading => 'Resolving graph nodes…';

  @override
  String get cancelLoadingAction => 'Cancel loading';

  @override
  String get emptyGraphMessage => 'This project has no graph nodes yet';

  @override
  String get notFrameworkProjectMessage =>
      'This folder is missing the configuration this framework requires (both .claude/VERSION and the type table are absent) — it does not use this framework';

  @override
  String get notFrameworkProjectExplanation =>
      'This app needs either .claude/VERSION or the type table (.claude/skills/doc/doc_system/core/tracking_schema.json) to determine this project\'s framework version';

  @override
  String schemaUnconsumableMessage(String version) {
    return 'This project\'s framework version ($version) predates the machine-readable export of the graph type table';
  }

  @override
  String schemaUnconsumableDegradedExplanation(String builtinVersion) {
    return 'You can view this with the app\'s built-in schema (v$builtinVersion); tier-B edges will not render';
  }

  @override
  String schemaIncompatibleMessage(String appVersion, String projectVersion) {
    return 'This app supports schema version $appVersion; this project uses $projectVersion, which is incompatible';
  }

  @override
  String get schemaVersionUnreadableMessage =>
      'The version of this project\'s schema file cannot be read. Regenerate the schema in that project and open it again';

  @override
  String get emptyUcMessage => 'This project has no UC nodes yet';

  @override
  String get flowUnstructuredMessage =>
      'No structured flow has been written yet';

  @override
  String get flowParseFailedMessage =>
      'This UC\'s flow block failed to parse. Open the source file to fix it.';

  @override
  String get swimlaneFlowParseFailedHint =>
      'Some flow blocks in this UC failed to parse; the lanes show the first valid block only';

  @override
  String get ucUnsetPrompt => 'Select a UC to view its flow';

  @override
  String get ucSelectorTitle => 'Select a UC';

  @override
  String get emptyProposalMessage => 'This project has no proposals yet';

  @override
  String get ticketsUnassignedSection => 'Unassigned';

  @override
  String get ticketsNoTopicFilesNotice => 'This project has no topic files';

  @override
  String get emptyTicketsMessage => 'This project has no tickets yet';

  @override
  String corruptedTicketsBadge(int count) {
    return '$count corrupted';
  }

  @override
  String get gapReportScanning => 'Scanning for gaps…';

  @override
  String get cancelScanAction => 'Cancel';

  @override
  String get noGapsMessage => 'No gaps detected';

  @override
  String get noGapsScanScope => 'Scanned all nodes and edges';

  @override
  String get sourceFileMissingMessage => 'Source file no longer exists';

  @override
  String lastKnownPathLabel(String path) {
    return 'Last known path: $path';
  }

  @override
  String get switcherChooseFolderPrompt => 'Choose a folder…';

  @override
  String get switcherChooseOtherFolder => 'Choose another';

  @override
  String get navDomain => 'Domain';

  @override
  String get navUcFlow => 'UC Flow';

  @override
  String get navTraceability => 'Traceability';

  @override
  String get navTickets => 'Tickets';

  @override
  String get navGaps => 'Gaps';

  @override
  String get navNodeDetail => 'Node Detail';

  @override
  String get projectSwitcherEntryLabel => 'Switch project';

  @override
  String get domainSwitchToMatrixAction => 'Switch to Matrix';

  @override
  String get domainSwitchToSwimlaneAction => 'Switch to Swimlane';

  @override
  String get ticketsSwitchToListAction => 'Switch to List';

  @override
  String get ticketsSwitchToTopicAction => 'Switch to Topic';

  @override
  String get openDocsFolderAction => 'Open docs Folder';

  @override
  String get openedExternallyMessage => 'Opened externally';

  @override
  String get viewSchemaDetailAction => 'View Details';

  @override
  String get useBuiltinSchemaAction => 'View with the app\'s built-in schema';

  @override
  String get gotoGapsReportAction => 'Go to Gap Report';

  @override
  String get openSourceFileAction => 'Open Source File';

  @override
  String get sourceFileNotFoundSnackbarMessage => 'File not found';

  @override
  String get externalOpenFailedMessage =>
      'Could not open with the default application';

  @override
  String get refreshAction => 'Refresh';

  @override
  String get viewRelationsAction => 'View Relations';

  @override
  String get backAction => 'Back';

  @override
  String get startLoadAction => 'Start Loading';

  @override
  String get rescanAction => 'Rescan';

  @override
  String get cancelInProgressAction => 'Cancelling…';

  @override
  String domainLoadingProcessedCount(int count) {
    return '$count nodes processed';
  }

  @override
  String gapsScanningProcessedCount(int count) {
    return '$count items scanned';
  }

  @override
  String get noNodeSelectedMessage => 'No node selected';

  @override
  String get gotoTraceabilityAction => 'Go to Traceability View';

  @override
  String projectUnavailableReasonLabel(String reason) {
    return 'Unavailable: $reason';
  }

  @override
  String get switcherChooseFolderUnavailableReason =>
      'Could not open the folder picker; the app may not be installed correctly';

  @override
  String switcherFolderUnavailableReason(String reason) {
    return 'Folder unavailable: $reason';
  }

  @override
  String get probeTimeoutReason => 'May be an unmounted disk';

  @override
  String get probingReason => 'Checking…';

  @override
  String get sourceFileStillMissingMessage => 'File still not found';

  @override
  String get sourceFileUnparsableMessage =>
      'File exists but cannot be parsed; see the gap report';

  @override
  String get expanderLabel => 'Expand or collapse';

  @override
  String get searchPlaceholder => 'Search';

  @override
  String get fieldEmptyValue => 'Not set';

  @override
  String dropdownA11yLabel(String label, String value) {
    return '$label, current: $value';
  }

  @override
  String get referencePickerNoMatch => 'No matching items';

  @override
  String get searchClearAction => 'Clear search';

  @override
  String get filterAllOption => 'All';

  @override
  String filterA11yLabel(String label, String value) {
    return '$label filter, current: $value';
  }

  @override
  String get filterStatusLabel => 'Status';

  @override
  String get filterPriorityLabel => 'Priority';

  @override
  String sortA11yLabel(String label, String order) {
    return '$label, sortable, current: $order';
  }

  @override
  String get sortNone => 'Unsorted';

  @override
  String get sortAscending => 'Ascending';

  @override
  String get sortDescending => 'Descending';

  @override
  String get columnId => 'ID';

  @override
  String get columnTitle => 'Title';

  @override
  String get columnStatus => 'Status';

  @override
  String get columnPriority => 'Priority';

  @override
  String get columnBlockedBy => 'blockedBy';

  @override
  String get columnStep => 'Step';

  @override
  String get columnDomain => 'Domain';

  @override
  String get columnEvents => 'Events';

  @override
  String matrixCellA11yLabel(String domain, String uc, String relation) {
    return '$domain × $uc: $relation';
  }

  @override
  String get legendDirect => 'Direct';

  @override
  String get legendIndirect => 'Indirect';

  @override
  String get legendNone => 'None';

  @override
  String matrixSubtotalA11yLabel(int count) {
    return 'Subtotal $count';
  }

  @override
  String laneA11yLabel(String name) {
    return 'Lane $name';
  }

  @override
  String get laneNodeActive => 'Active';

  @override
  String get laneNodeInactive => 'Inactive';

  @override
  String stepNumberA11yLabel(int number) {
    return 'Step $number';
  }

  @override
  String get gapMarkerLabel => 'Gap';

  @override
  String get damagedEdgeMarkerLabel => 'Edge damaged';

  @override
  String get damagedDetailMarkerLabel => 'Detail damaged';

  @override
  String relationItemA11yLabel(String id) {
    return 'Related node $id';
  }

  @override
  String get relationProposedLabel => 'Proposed';

  @override
  String relationItemProposedA11yLabel(String id) {
    return 'Related node $id, proposed edge, shape may change';
  }

  @override
  String get swimlaneScreenLaneName => 'Screen';

  @override
  String get swimlaneUnplacedLaneName => 'Unplaced';

  @override
  String get currentProjectA11yLabel => 'Current project';

  @override
  String get degradedSchemaShortLabel => 'Built-in schema';

  @override
  String projectSummaryLabel(int nodes, int tickets) {
    return '$nodes nodes · $tickets tickets';
  }

  @override
  String healthBadgeA11yLabel(int count) {
    String _temp0 = intl.Intl.pluralLogic(
      count,
      locale: localeName,
      other: '$count issues',
      one: '1 issue',
    );
    return '$_temp0';
  }

  @override
  String get switcherTitle => 'Switch project';

  @override
  String get schemaKnownRangeLabel => 'Supported schema version range';

  @override
  String schemaKnownRangeValue(String appVersion) {
    return 'Up to $appVersion';
  }

  @override
  String treeDepthA11yLabel(int depth) {
    return 'Level $depth';
  }

  @override
  String get openExternallyA11yLabel => 'Opens externally';

  @override
  String get loadingSkeletonA11yLabel => 'Loading';

  @override
  String get cellDetailPrompt => 'Select a cell to view details';

  @override
  String get cellDetailNotInvolved => 'This domain is not involved in this UC';

  @override
  String get cellDetailCloseAction => 'Close';

  @override
  String get cellDetailViewInSwimlaneAction => 'View in swimlane';

  @override
  String get swimlaneUcUnsetPrompt =>
      'No UC selected: select a cell in the matrix, or choose a UC in UC Flow';

  @override
  String get swimlaneProjectionPendingPrompt =>
      'Preparing swimlane: this UC\'s steps appear when the scan completes';

  @override
  String swimlanePanelTitle(String ucId, String ucTitle) {
    return '$ucId $ucTitle';
  }

  @override
  String degradedSchemaBadgeLabel(
    String builtinVersion,
    String projectVersion,
  ) {
    return 'Degraded schema (builtin $builtinVersion / project $projectVersion)';
  }

  @override
  String inferredVersionBadgeLabel(String inferredVersion) {
    return 'Version inferred from schema (v$inferredVersion)';
  }

  @override
  String get modeMatrixLabel => 'Matrix';

  @override
  String get modeSwimlaneLabel => 'Swimlane';

  @override
  String get modeListLabel => 'List';

  @override
  String get modeTopicLabel => 'Topic';

  @override
  String ticketsSummaryLabel(int from, int to, int total) {
    return 'Showing $from–$to of $total';
  }

  @override
  String get ticketsVirtualScrollNote => 'Virtual scrolling, no pagination';

  @override
  String topicSectionSummary(int count, String priority) {
    return '($count tasks, top priority=$priority)';
  }

  @override
  String gapSectionCount(int count) {
    return '$count items';
  }

  @override
  String get gapCategoryParseFailure => 'Parse Failures';

  @override
  String get gapCategoryFlowBlockMalformed => 'Flow Block Parse Failures';

  @override
  String get gapCategoryNonDomainPathsMalformed =>
      'Malformed Non-domain Path List';

  @override
  String get gapCategoryTopicFilesMalformed =>
      'Unreadable or Inconsistent Topic Files';

  @override
  String get gapTopicFilesUnreadable => 'Could not read the topic file';

  @override
  String gapTopicFilesUnregisteredTopics(int count) {
    String _temp0 = intl.Intl.pluralLogic(
      count,
      locale: localeName,
      other: '$count topic names are not in the topic registry',
      one: '1 topic name is not in the topic registry',
    );
    return '$_temp0';
  }

  @override
  String get gapCategoryGraphDefect => 'Graph Defects';

  @override
  String get gapCategoryGraphDefectFlow => 'Flow Defects';

  @override
  String get gapParseNoFrontmatter => 'No frontmatter';

  @override
  String get gapParseFrontmatterUnclosed => 'Frontmatter is not closed';

  @override
  String get gapParseFrontmatterNotMap => 'Frontmatter is empty or not a map';

  @override
  String get gapParseYamlInvalid => 'The frontmatter YAML could not be parsed';

  @override
  String get gapParseUnreadableEncoding =>
      'Could not read the file: invalid encoding';

  @override
  String get gapParseUnreadablePermission =>
      'Could not read the file: permission denied';

  @override
  String get gapParseUnreadableMissing =>
      'Could not read the file: it no longer exists';

  @override
  String gapParseTypeAmbiguous(String types) {
    return 'Type is ambiguous; candidates: $types';
  }

  @override
  String get gapFlowBlockMalformed =>
      'The flow block failed to parse; fix it and rescan';

  @override
  String gapNonDomainPathsNonStringElements(int count) {
    String _temp0 = intl.Intl.pluralLogic(
      count,
      locale: localeName,
      other: '$count non-string elements in the list',
      one: '1 non-string element in the list',
    );
    return '$_temp0';
  }

  @override
  String get gapNonDomainPathsYamlInvalid =>
      'The list file\'s YAML could not be parsed';

  @override
  String gapNonDomainPathsKeyMissing(String key) {
    return 'The list file is missing the $key key';
  }

  @override
  String gapNonDomainPathsNotList(String key) {
    return 'The value of $key in the list file is not a list';
  }

  @override
  String gapDanglingRefTargetMissing(String field, String value) {
    return '$value in $field does not exist';
  }

  @override
  String gapDanglingRefTargetDuplicated(String field, String value) {
    return '$value in $field matches more than one node';
  }

  @override
  String gapMalformedRefInvalidShape(String field, String value) {
    return 'The value $value in $field is malformed';
  }

  @override
  String gapMalformedRefPatternMismatch(String field, String value) {
    return 'The value $value in $field does not match the ID pattern';
  }

  @override
  String gapMalformedRefSelfReference(String field) {
    return '$field refers to the node itself';
  }

  @override
  String gapDuplicateId(String id, int count, String paths) {
    return 'ID $id appears in $count files: $paths';
  }

  @override
  String gapMultiSource(String edgeType, String targets) {
    return '$edgeType allows one target but points to $targets';
  }

  @override
  String gapFlowEventUnresolved(String stepId, String field, String value) {
    return 'Step $stepId: $field refers to an event that does not exist: $value';
  }

  @override
  String gapFlowRefUnresolved(String stepId, String field, String value) {
    return 'Step $stepId: $field cannot be resolved: $value';
  }

  @override
  String gapFlowStepIdDuplicated(String stepId) {
    return 'Step ID $stepId is duplicated in this UC';
  }

  @override
  String gapTraversesUndeclared(String stepId, String value) {
    return 'Step $stepId: traverses has an undeclared domain: $value';
  }

  @override
  String gapTraversesMissing(String stepId) {
    return 'Step $stepId is missing the traverses field';
  }

  @override
  String gapDomainDeclaredTwice(String domain, String bundles) {
    return 'Domain $domain is declared by more than one DomainBundle: $bundles';
  }

  @override
  String gapIsolatedNode(String nodeType, String nodeId) {
    return '$nodeType $nodeId has no relations';
  }

  @override
  String gapMissingRequiredEdge(
    String nodeType,
    String nodeId,
    String edgeType,
  ) {
    return '$nodeType $nodeId is missing a required relation: $edgeType';
  }

  @override
  String gapMissingRequiredEdgeAnyOf(
    String nodeType,
    String nodeId,
    String edgeTypes,
  ) {
    return '$nodeType $nodeId needs at least one relation: $edgeTypes';
  }

  @override
  String get gapCategoryOrphanEvent => 'Orphan Events';

  @override
  String get gapCategoryEventDeclarationMismatch =>
      'Event Declaration Mismatch';

  @override
  String gapItemLineLabel(int lineNumber) {
    return 'Line $lineNumber';
  }

  @override
  String get scanCompleteNotificationTitle => 'Gap scan complete';

  @override
  String scanCompleteNotificationBody(int count) {
    return '$count gaps detected';
  }

  @override
  String get scanCompleteNoGapsNotificationBody => 'No gaps detected';

  @override
  String scanCompleteSnackbarMessage(int count) {
    return 'Scan complete: $count gaps detected';
  }

  @override
  String get scanCompleteNoGapsSnackbarMessage =>
      'Scan complete: no gaps detected';

  @override
  String get scanCompleteUndeterminableNotificationBody =>
      'Gaps could not be determined. See the gap report for the reason.';

  @override
  String get scanCompleteUndeterminableSnackbarMessage =>
      'Scan finished: gaps could not be determined';

  @override
  String get scanCompleteWatchNotificationTitle => 'Gap report updated';

  @override
  String scanCompleteWatchNotificationBody(int count) {
    return 'Rescanned after file changes: $count gaps now';
  }

  @override
  String get gapsUndeterminableReasonScanFailed =>
      'An unexpected error occurred during the scan, so gaps cannot be determined. Try rescanning.';

  @override
  String get viewGapsAction => 'View';

  @override
  String get projectUnreadyReasonNotSelected => 'No project selected yet';

  @override
  String get projectUnreadyReasonLoading => 'Graph loading';

  @override
  String get projectUnreadyReasonIncompatible =>
      'This project is not usable with this app';

  @override
  String get projectUnreadyReasonLoadFailed => 'Graph failed to load';

  @override
  String get domainLoadFailedMessage =>
      'An unexpected error occurred while scanning this project, so the graph could not be loaded.';

  @override
  String domainGraphUnavailableMessage(String appVersion) {
    return 'This project\'s schema version is outside the range this app knows (up to $appVersion), so the latest scan could not build the graph. Until the schema is fixed or regenerated, rescanning will give the same result';
  }

  @override
  String traceabilityGraphUnavailableMessage(String appVersion) {
    return 'This project\'s schema version is outside the range this app knows (up to $appVersion), so the latest scan could not build the graph and the traceability view is unavailable. You can rescan from the Domain view';
  }

  @override
  String nodeDetailGraphUnavailableMessage(String appVersion) {
    return 'This project\'s schema version is outside the range this app knows (up to $appVersion), so the latest scan could not build the graph and node details are unavailable. You can rescan from the Domain view';
  }

  @override
  String nodeDetailNodeAbsentMessage(String nodeId) {
    return 'Node $nodeId is not in the current graph';
  }

  @override
  String get nodeDetailNodeAbsentHint =>
      'It may have been deleted, renamed to another ID, or excluded because of a duplicate ID';

  @override
  String get domainGraphUnavailableScanning => 'Scanning…';

  @override
  String get reloadAction => 'Reload';

  @override
  String get gotoDomainViewAction => 'Go to Domain View';

  @override
  String traceabilityNoDownstream(String layer) {
    return '(No $layer yet)';
  }

  @override
  String get ticketsFiltersClearedSnackbarMessage =>
      'Search and filters cleared to show the target ticket';

  @override
  String get ticketsTargetNotFoundMessage =>
      'Ticket not found; it may have been removed';

  @override
  String get undoAction => 'Undo';

  @override
  String get columnEvent => 'Event';

  @override
  String get columnEmitter => 'Emitted by';

  @override
  String get columnConsumer => 'Consumed by';

  @override
  String eventFlowStepDomain(String step, String domain) {
    return '$step · $domain';
  }

  @override
  String eventOutsideUc(String domains) {
    return 'Outside this UC ($domains)';
  }

  @override
  String get eventOutsideUcBare => 'Outside this UC';

  @override
  String get orphanEventMarkerLabel => 'Orphan event';

  @override
  String get builtinPathPatternBadgeLabel =>
      'Path patterns from built-in schema';

  @override
  String get gapsUndeterminableTitle => 'Gaps cannot be determined';

  @override
  String get gapsUndeterminableReasonVersionOutOfRange =>
      'The project schema version is outside the range this app knows and lacks path patterns, so node files cannot be identified; parse failures are not listed';

  @override
  String get gapsUndeterminableReasonNoPathPattern =>
      'Neither the project schema nor the built-in one has path patterns, so node files cannot be identified; parse failures are not listed';

  @override
  String pathDeclarationIncompleteLine(String detail, int count) {
    return 'Path declarations incomplete: $detail ($count paths affected)';
  }

  @override
  String pathDeclarationBundlesPartial(int declared, int total) {
    return '$declared of $total domains declared';
  }

  @override
  String pathDeclarationBundlesMalformed(int count) {
    return 'path declarations of $count domains are malformed';
  }

  @override
  String get pathDeclarationNonDomainMissing => 'non-domain path list missing';

  @override
  String get pathDeclarationNoBundles => 'no domains declared';

  @override
  String get pathDeclarationNoneLine => 'This project declares no paths';

  @override
  String get pathDeclarationNonDomainMalformed =>
      'non-domain path list is malformed';

  @override
  String get gapOrphanEventEmittedNotConsumed =>
      'Emitted by a step, but no step consumes it and no consumers are declared';

  @override
  String get gapOrphanEventConsumedNotEmitted =>
      'Consumed by a step, but no step emits it and no producers are declared';

  @override
  String gapEventConsumerUnmatched(String domain) {
    return 'Declared consumer $domain has no matching step that consumes this event';
  }

  @override
  String gapEventProducerUnmatched(String domain) {
    return 'Declared producer $domain has no matching step that emits this event';
  }

  @override
  String get openedWithoutEditorMessage =>
      'The selected editor is unavailable; opened with the default application';

  @override
  String get preferencesTitle => 'Preferences';

  @override
  String get preferencesEditorSystemOption =>
      'System default (no line positioning)';

  @override
  String get preferencesNoEditorsExplanation =>
      'No editor that can jump to a line was found on this machine. Supported editors: VS Code, VS Code Insiders, Cursor, Zed';

  @override
  String writeLogNavA11yLabel(String label, int count) {
    String _temp0 = intl.Intl.pluralLogic(
      count,
      locale: localeName,
      other: '$count failed',
      one: '1 failed',
    );
    return '$label, $_temp0';
  }

  @override
  String get navHistory => 'Change history';

  @override
  String get historyLoading => 'Reading git history';

  @override
  String historyLoadingProcessedCount(int count) {
    String _temp0 = intl.Intl.pluralLogic(
      count,
      locale: localeName,
      other: '$count commits processed',
      one: '1 commit processed',
    );
    return '$_temp0';
  }

  @override
  String get historyPeriodDefaultLabel => 'Default period';

  @override
  String get historyPeriodRecent30Label => 'Last 30 days';

  @override
  String get historyPeriodAllLabel => 'All history';

  @override
  String historyPeriodSelectA11yHint(String period) {
    return 'Filter events by $period';
  }

  @override
  String historyPeriodSinceTag(String tag) {
    return 'Since $tag';
  }

  @override
  String historyPeriodSummary(String period, int count) {
    String _temp0 = intl.Intl.pluralLogic(
      count,
      locale: localeName,
      other: '$count events',
      one: '1 event',
    );
    return '$period · $_temp0';
  }

  @override
  String get historyIncludeTicketCreatedLabel => 'Include ticket creation';

  @override
  String historyShallowCloneBadge(String boundaryDate) {
    return 'History incomplete: changes before $boundaryDate are not included';
  }

  @override
  String get columnChange => 'Change';

  @override
  String get columnEdgeType => 'Edge type';

  @override
  String get columnDeclarer => 'Declarer';

  @override
  String get columnCounterpart => 'Counterpart';

  @override
  String get columnCommit => 'Commit';

  @override
  String get columnDate => 'Date';

  @override
  String get columnAuthorMessage => 'Author and message';

  @override
  String get historyEventAdded => 'Added';

  @override
  String get historyEventRemoved => 'Removed';

  @override
  String historyEventAuthorMessage(String author, String subject) {
    return '$author: $subject';
  }

  @override
  String historyEventA11yLabel(
    String change,
    String edgeType,
    String declarer,
    String counterpart,
    String hash,
    String date,
    String author,
    String subject,
  ) {
    return '$change $edgeType, $declarer to $counterpart, commit $hash, $date, $author: $subject';
  }

  @override
  String get historyEmptyMessage => 'No relationship changes in this period';

  @override
  String get historyShowAllAction => 'Show all history';

  @override
  String get historyNoCommitsMessage => 'This project has no commits yet';

  @override
  String get historyNotGitMessage =>
      'This project is not a git repository, so its change history cannot be read';

  @override
  String get historyGitMissingMessage => 'The git command was not found';

  @override
  String get historyGitMissingExplanation =>
      'Install git, or make sure git is on your PATH';

  @override
  String get historyRecheckAction => 'Check again';

  @override
  String get historyLoadFailedMessage => 'Failed to read git history';

  @override
  String historyLoadFailedDetail(String reason) {
    return 'Reason: $reason';
  }

  @override
  String get retryAction => 'Retry';

  @override
  String get historyCancelledMessage => 'Reading was cancelled';

  @override
  String get historyReloadAction => 'Read again';

  @override
  String preferencesEditorAppliedMessage(String editor) {
    return 'Now using $editor; takes effect the next time a source file is opened';
  }

  @override
  String get preferencesEditorSaveFailedMessage =>
      'Could not save the editor setting';

  @override
  String get sidebarSettingsLabel => 'Settings';

  @override
  String get keyboardShortcutsTitle => 'Keyboard Shortcuts';

  @override
  String get shortcutOpenPreferencesAction => 'Open Preferences';

  @override
  String get shortcutCloseSwitcherAction => 'Close the project switcher';

  @override
  String get shortcutCloseSchemaDetailAction =>
      'Close the schema details panel';

  @override
  String get shortcutClearCellAction => 'Clear the selected matrix cell';

  @override
  String get shortcutCloseFilterMenuAction => 'Close the filter menu';

  @override
  String get shortcutClosePanelAction =>
      'Close the Preferences or Keyboard Shortcuts panel';

  @override
  String get shortcutMoveFocusAction =>
      'Move focus in order (Shift+Tab moves back)';

  @override
  String get shortcutActivateAction => 'Activate the focused button or item';

  @override
  String get shortcutOpenFilterMenuAction => 'Open the focused filter menu';

  @override
  String get shortcutMoveInFilterMenuAction =>
      'Move between options in the filter menu';

  @override
  String get shortcutContextAnywhere => 'Anywhere';

  @override
  String get shortcutContextSwitcherOpen =>
      'While the project switcher is open';

  @override
  String get shortcutContextSchemaDetailOpen =>
      'While the schema details panel is open in the Domain view';

  @override
  String get shortcutContextCellSelected =>
      'When a matrix cell is selected in the Domain view and focus is in the matrix';

  @override
  String get shortcutContextFilterMenuOpen =>
      'While a filter menu is open in the Ticket list';

  @override
  String get shortcutContextPanelOpen => 'While either panel is open';

  @override
  String get shortcutContextFilterFocused =>
      'When a filter button in the Ticket list has focus';

  @override
  String shortcutRowA11yLabel(String keys, String action, String context) {
    return '$keys: $action, $context';
  }

  @override
  String get sourceChainTitle => 'Source chain';

  @override
  String sourceChainNoUpstream(String layer) {
    return '(Missing upstream $layer)';
  }

  @override
  String get editDiscardAndReloadAction => 'Discard and reload';

  @override
  String get editBannerExternallyModifiedWarning =>
      'This file was changed outside the app. Unsent values are kept; discard and reload to load the current file';

  @override
  String get editBannerExternallyModifiedBlocked =>
      'This file was changed outside the app, so this write was not performed. Discard and reload to continue editing';

  @override
  String get editBannerReloadFailed =>
      'Could not reload this file. Try Discard and reload again';

  @override
  String get readonlyWorkspaceNotGitBadge =>
      'This folder is not a git repository, so it cannot be edited in the app';

  @override
  String get readonlyWorkspaceGitMissingBadge =>
      'git was not found, so files cannot be edited in the app';

  @override
  String get writeLogTitle => 'Write Log';

  @override
  String get nodeDetailBodyUnavailableMessage =>
      'Cannot show the body: the file changed or became unreadable after the last scan. It will update after the next scan';

  @override
  String get editFieldsAction => 'Edit fields';

  @override
  String get nodeDetailEditReadFailedMessage =>
      'Could not read this file, so editing did not start';

  @override
  String fieldValueOutOfDomain(String value) {
    return 'Current value \"$value\" is not an allowed value';
  }

  @override
  String get fieldDraftUnsentHint =>
      'Not sent yet (Enter to send, Esc to revert)';

  @override
  String get fieldDraftUnsentHintMultiLine =>
      'Not sent yet (⌘Enter to send, Esc to revert)';

  @override
  String get fieldWriteInProgress => 'Writing';

  @override
  String get fieldSeeWriteLogHint => 'See the write log for how to restore';

  @override
  String get fieldBlockedSnapshotFailed =>
      'Could not create a snapshot, so the file was not changed';

  @override
  String get fieldBlockedRewriteNotIsolated =>
      'This field cannot be changed on its own, so the file was not changed. Use an external editor';

  @override
  String get fieldIoFailed =>
      'Reading or writing failed, so the file was not changed';

  @override
  String get fieldNotEditableHint =>
      'This field cannot be edited in the app yet';

  @override
  String get fieldRequiredEmpty =>
      'This field is required, so the blank value was not sent';

  @override
  String get validationRunning => 'Validating';

  @override
  String get validationPassed => 'Validation passed';

  @override
  String validationFailed(int count) {
    String _temp0 = intl.Intl.pluralLogic(
      count,
      locale: localeName,
      other: '$count new issues found',
      one: '1 new issue found',
    );
    return '$_temp0';
  }

  @override
  String get validationUnavailable => 'Could not validate';

  @override
  String get validationUnavailableExecutableMissing =>
      'uv or the doc CLI was not found';

  @override
  String get validationUnavailableUnexpectedExitCode =>
      'The validator exited with an unexpected code';

  @override
  String get validationUnavailableUnparsableOutput =>
      'The validator\'s output could not be parsed';

  @override
  String get validationUnavailableTimedOut =>
      'Validation took longer than 30 seconds and was stopped';

  @override
  String get validationUnavailableBaselineNotReady =>
      'The validation baseline was not ready before the write';

  @override
  String get validationUnavailableNoApplicableChecks =>
      'No checks apply to this document';

  @override
  String get radioYes => 'Yes';

  @override
  String get radioNo => 'No';

  @override
  String get editDoneAction => 'Done';

  @override
  String get writeResultWritten => 'Written';

  @override
  String get writeResultBlocked => 'Not written';

  @override
  String get writeResultIoFailed => 'Read or write failed';

  @override
  String get writeResultExternallyModified =>
      'The file was changed outside the app, so this write was not performed';

  @override
  String get writeLogEmptyMessage =>
      'No files have been written in the app since it was opened';

  @override
  String get writeLogColumnPath => 'Path';

  @override
  String get writeLogColumnField => 'Field';

  @override
  String get writeLogColumnResult => 'Write result';

  @override
  String get writeLogColumnValidation => 'Validation';

  @override
  String get writeLogColumnRestore => 'How to restore';

  @override
  String writeLogProjectLabel(String project) {
    return 'Project: $project';
  }

  @override
  String get writeLogSnapshotExpiryNote =>
      'git keeps the snapshot for about two weeks (gc.pruneExpire); it may be removed after that';

  @override
  String writeLogRowA11yLabel(
    String pathLabel,
    String path,
    String fieldLabel,
    String field,
    String resultLabel,
    String result,
    String validationLabel,
    String validation,
  ) {
    return '$pathLabel $path, $fieldLabel $field, $resultLabel $result, $validationLabel $validation';
  }
}
