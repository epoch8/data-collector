import 'package:data_collector/core/api/api_environment.dart';
import 'package:data_collector/features/history/package_admin_link.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('admin card url uses the local package id', () {
    final uri = packageAdminWorkspaceUri(
      projectId: 'korovas',
      packageId: 'pkg_1',
    );
    expect(uri, isNotNull);
    expect(
      uri.toString(),
      '${ApiEnvironment.normalizedBaseUrl()}/ui/projects/korovas/packages/pkg_1/',
    );
  });

  test('admin card url encodes spaces in the project id', () {
    final uri = packageAdminWorkspaceUri(
      projectId: 'farm 1',
      packageId: 'pkg_2',
    );
    expect(uri, isNotNull);
    expect(uri.toString(), contains('/ui/projects/farm%201/packages/pkg_2/'));
  });

  test('admin card url is absent without ids', () {
    expect(
      packageAdminWorkspaceUri(projectId: '', packageId: 'pkg_1'),
      isNull,
    );
    expect(
      packageAdminWorkspaceUri(projectId: 'korovas', packageId: ''),
      isNull,
    );
  });
}
