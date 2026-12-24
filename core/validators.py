import io
import os
import re

from django.conf import settings
from django.core.exceptions import ValidationError
from PIL import Image, UnidentifiedImageError

INDIAN_MOBILE_REGEX = re.compile(r'^[6-9]\d{9}$')
PINCODE_REGEX = re.compile(r'^[1-9]\d{5}$')
ALLOWED_IMAGE_FORMATS = {'JPEG', 'PNG', 'WEBP'}
ALLOWED_IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp'}


def normalize_email_address(email: str) -> str:
    """Trim outer whitespace and lowercase the entire address. Never strip dots or plus tags."""
    if not isinstance(email, str):
        return ''
    return email.strip().lower()


def normalize_indian_mobile(raw_phone: str) -> str:
    """Normalize Indian mobile inputs (+91, 0 prefix, spaces/dashes) to +91XXXXXXXXXX."""
    if not isinstance(raw_phone, str):
        raise ValidationError('Enter a valid 10-digit Indian mobile number.')
    cleaned = re.sub(r'[\s\-().]+', '', raw_phone.strip())
    if cleaned.startswith('+91'):
        digits = cleaned[3:]
    elif cleaned.startswith('0091'):
        digits = cleaned[4:]
    elif len(cleaned) == 12 and cleaned.startswith('91'):
        digits = cleaned[2:]
    elif len(cleaned) == 11 and cleaned.startswith('0'):
        digits = cleaned[1:]
    else:
        digits = cleaned

    if not INDIAN_MOBILE_REGEX.match(digits):
        raise ValidationError(
            'Enter a valid 10-digit Indian mobile number (for example, +91 98765 43210).'
        )
    return f'+91{digits}'


def validate_indian_mobile(raw_phone: str) -> None:
    normalize_indian_mobile(raw_phone)


def normalize_pincode(raw_pincode: str) -> str:
    if not isinstance(raw_pincode, str):
        raise ValidationError('Enter a valid 6-digit Indian PIN code.')
    cleaned = re.sub(r'\s+', '', raw_pincode.strip())
    if not PINCODE_REGEX.match(cleaned):
        raise ValidationError('Enter a valid 6-digit Indian PIN code.')
    return cleaned


def validate_pincode(raw_pincode: str) -> None:
    normalize_pincode(raw_pincode)


def validate_image_upload(file_obj) -> None:
    """Validate uploaded product photo size, extension, and actual image header."""
    max_mb = getattr(settings, 'MAX_IMAGE_UPLOAD_MB', 5)
    if file_obj.size > max_mb * 1024 * 1024:
        raise ValidationError(f'Image file must be {max_mb} MB or smaller.')

    ext = os.path.splitext(getattr(file_obj, 'name', '') or '')[1].lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValidationError('Upload a JPG, PNG, or WebP image file.')

    pos = file_obj.tell() if hasattr(file_obj, 'tell') else 0
    try:
        raw_bytes = file_obj.read()
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.verify()
            if img.format not in ALLOWED_IMAGE_FORMATS:
                raise ValidationError('Unsupported image format. Use JPG, PNG, or WebP.')
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise ValidationError('The uploaded file is not a valid image.') from exc
    finally:
        if hasattr(file_obj, 'seek'):
            file_obj.seek(pos)
