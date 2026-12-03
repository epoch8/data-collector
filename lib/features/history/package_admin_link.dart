import 'package:data_collector/core/api/api_environment.dart';
import 'package:data_collector/core/storage/database.dart';
import 'package:data_collector/l10n/app_localizations.dart';
import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';

/// Карточка пакета в админке. Идентификатор пакета задаёт телефон и тем же
/// значением отправляет его на сервер, поэтому отдельный ответ сервера не нужен.
Uri? packageAdminWorkspaceUri({
  required String projectId,
  required String packageId,
}) {
  final baseRaw = ApiEnvironment.normalizedBaseUrl();
  if (baseRaw.isEmpty || projectId.isEmpty || packageId.isEmpty) return null;
  final base = Uri.parse(baseRaw);
  final prefix = base.pathSegments.where((segment) => segment.isNotEmpty);
  return base.replace(
    pathSegments: [
      ...prefix,
      'ui',
      'projects',
      projectId,
      'packages',
      packageId,
      '',
    ],
  );
}

Future<void> openPackageAdminCard(BuildContext context, Package pkg) async {
  final loc = AppLocalizations.of(context);
  final uri = packageAdminWorkspaceUri(
    projectId: pkg.projectId,
    packageId: pkg.id,
  );
  if (uri == null) {
    _show(context, loc.adminLinkUnavailable);
    return;
  }
  try {
    final opened = await launchUrl(uri, mode: LaunchMode.externalApplication);
    if (!opened && context.mounted) {
      _show(context, loc.adminLinkOpenFailed);
    }
  } catch (_) {
    if (context.mounted) _show(context, loc.adminLinkOpenFailed);
  }
}

void _show(BuildContext context, String message) {
  ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(message)));
}
