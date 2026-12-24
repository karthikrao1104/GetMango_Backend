import logging

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import status
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger(__name__)


def custom_exception_handler(exc, context):
    """Return consistent JSON error envelopes without leaking stack traces or internals."""
    if isinstance(exc, DjangoValidationError):
        if hasattr(exc, 'message_dict'):
            exc = DRFValidationError(exc.message_dict)
        else:
            exc = DRFValidationError(exc.messages)

    response = drf_exception_handler(exc, context)
    if response is None:
        logger.exception('Unhandled API error in %s', context.get('view').__class__.__name__ if context.get('view') else 'unknown')
        return Response(
            {
                'code': 'server_error',
                'detail': 'Something went wrong on our side. Please try again in a moment.',
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    data = response.data
    code = getattr(exc, 'default_code', 'error')
    if isinstance(data, dict):
        if 'code' not in data:
            if response.status_code == 403 and 'CSRF' in str(data.get('detail', '')).upper():
                code = 'csrf_failed'
            elif response.status_code == 401:
                code = 'authentication_required'
            elif response.status_code == 429:
                code = 'rate_limited'
            elif response.status_code == 400:
                code = 'validation_error'
            elif response.status_code == 404:
                code = 'not_found'
            elif response.status_code == 409:
                code = 'conflict'
            if 'detail' in data and len(data) == 1:
                response.data = {'code': code, 'detail': data['detail']}
            else:
                response.data = {
                    'code': code,
                    'detail': 'Please check the highlighted fields and try again.',
                    'fields': data,
                }
    elif isinstance(data, list):
        response.data = {
            'code': 'validation_error',
            'detail': ' '.join(str(x) for x in data),
        }

    return response
