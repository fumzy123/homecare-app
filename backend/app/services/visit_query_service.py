"""Reusable calendar reporting; scheduling remains owned by ShiftService."""
from datetime import datetime, time, timedelta

from app.repositories.progress_note_repository import ProgressNoteRepository
from app.services.query_results import page


class VisitQueryService:
    def __init__(self, shift_service):
        self.shift_service = shift_service
        self.org_id = shift_service.org_id
        self.note_repo = ProgressNoteRepository(shift_service.db)

    def _occurrences(self, from_date, to_date, worker_id=None, client_id=None, statuses=None):
        # All recurrence, rescheduling, cancellation and tenant rules stay in scheduling.
        rows = self.shift_service.get_shifts(
            from_date, to_date, worker_id=worker_id, client_id=client_id,
            completion_statuses=statuses, calendar_window=True,
        )
        return sorted((r for r in rows if not r.replacement_shift_id),
                      key=lambda r: (r.start_time, str(r.shift_id), r.date))

    @staticmethod
    def _row(r):
        return {'shift_id': r.shift_id, 'occurrence_date': r.date,
                'start_time': r.start_time, 'end_time': r.end_time,
                'status': r.completion_status, 'worker_id': r.worker.id if r.worker else None,
                'worker_name': f'{r.worker.first_name} {r.worker.last_name}' if r.worker else None,
                'client_id': r.client.id, 'client_name': f'{r.client.first_name} {r.client.last_name}'}

    def search(self, from_date, to_date, worker_id=None, client_id=None, statuses=None, limit=100, offset=0):
        rows = self._occurrences(from_date, to_date, worker_id, client_id, statuses)
        result = page(rows, limit=limit, offset=offset, key='visits')
        result['visits'] = [self._row(r) for r in result['visits']]
        return result

    def aggregate(self, from_date, to_date, worker_id=None, client_id=None, statuses=None, group_by='none'):
        rows = self._occurrences(from_date, to_date, worker_id, client_id, statuses)
        start = datetime.combine(from_date, time.min)
        end = datetime.combine(to_date + timedelta(days=1), time.min)
        groups = {}
        total_seconds = 0
        for r in rows:
            # Clip overnight durations to the requested calendar window.
            seconds = max(0, (min(r.end_time, end) - max(r.start_time, start)).total_seconds())
            total_seconds += seconds
            key = (str(r.worker.id) if r.worker else 'unassigned') if group_by == 'worker' else (
                str(r.client.id) if group_by == 'client' else r.completion_status.value if group_by == 'status' else 'all')
            label = (f'{r.worker.first_name} {r.worker.last_name}' if r.worker else 'Unassigned') if group_by == 'worker' else (
                f'{r.client.first_name} {r.client.last_name}' if group_by == 'client' else key)
            group = groups.setdefault(key, {'key': key, 'label': label, 'visit_count': 0, 'seconds': 0})
            group['visit_count'] += 1
            group['seconds'] += seconds
        result_groups = []
        for key in sorted(groups):
            group = groups[key]
            result_groups.append({**{k: v for k, v in group.items() if k != 'seconds'},
                                  'hours': round(group['seconds'] / 3600, 2)})
        return {'visit_count': len(rows), 'hours': round(total_seconds / 3600, 2),
                **page(result_groups, key='groups'),
                'hours_basis': 'Effective scheduled duration clipped to the date window; completed status is provisional delivered care, not clocked attendance.',
                'count_basis': 'Occurrences overlapping the window in non-deleted active shift series; replacement predecessors excluded.'}

    def documentation(self, from_date, to_date, worker_id=None, client_id=None, statuses=None,
                      documentation_status='all', limit=100, offset=0):
        rows = self._occurrences(from_date, to_date, worker_id, client_id, statuses)
        # Fetch note presence in a batch. Never load note content for a presence query.
        present = self.note_repo.documented_occurrences(self.org_id, [r.shift_id for r in rows])
        result = []
        for r in rows:
            status = 'submitted' if (r.shift_id, r.date) in present else 'missing'
            if documentation_status == 'all' or status == documentation_status:
                result.append({**self._row(r), 'documentation_status': status})
        return {**page(result, limit=limit, offset=offset, key='visits'),
                'basis': 'Submitted means a progress note with at least one entry; presence does not verify content quality.'}
