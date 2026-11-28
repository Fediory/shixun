"""Public integration contract v0.1. Stubs do not mutate any state.

The existing CLI remains in app.py until the integration stage.
"""


def _pending():
    return {
        'ok': False, 'code': 'NOT_IMPLEMENTED',
        'message': '接口契约已建立，业务接入尚未实现；请使用现有 app.py CLI。',
        'questions': [], 'version': None,
        'data': dict(events=[], invitations=[], approvals=[], schedule=[],
                     gaps=[], metrics={}, change_orders=[], logs=[]),
    }


def submit_leave_event(request_id, payload, expected_version=None):
    return _pending()


def handle_candidate_reply(request_id, invitation_id, employee_id, answer,
                           reason='', expected_version=None):
    return _pending()


def approve_or_assign_transfer(request_id, event_id, action, payload=None,
                               expected_version=None):
    return _pending()


def reset_demo_scenario(request_id, scenario_id='normal', expected_version=None):
    return _pending()


def get_dashboard_state():
    return _pending()
