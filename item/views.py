import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import render, get_object_or_404, redirect
from django.utils.safestring import mark_safe
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_POST

from core import images, storefront
from .models import Item, Category
from .forms import ItemForm



def items(request):
    # Sold pieces stay in the grid as proof the work sells, but always sort last.
    items = Item.objects.select_related('category').order_by('is_sold', '-created_at')
    categories = Category.objects.all()
    selected_category = request.GET.get('category', '')
    query = request.GET.get('q', '').strip()

    if selected_category:
        items = items.filter(category_id=selected_category)

    if query:
        items = items.filter(Q(name__icontains=query) | Q(description__icontains=query))

    sold_count = items.filter(is_sold=True).count()
    page = Paginator(items, 12).get_page(request.GET.get('page'))

    return render(
        request,
        'item/items.html',
        {
            'items': page,
            'page': page,
            'categories': categories,
            'selected_category': selected_category,
            'query': query,
            'sold_count': sold_count,
            'available_count': page.paginator.count - sold_count,
        },
    )

def structured_data(request, item, photos):
    """schema.org JSON-LD: lets Google show the price and stock with a result."""
    images = [photo.image.url for photo in (item, *photos) if photo.image]
    url = request.build_absolute_uri(item.get_absolute_url())
    data = {
        '@context': 'https://schema.org',
        '@type': 'Product',
        'name': item.name,
        'description': item.description,
        'sku': str(item.pk),
        'category': item.category.name,
        'material': item.material,
        'size': item.size,
        'image': [request.build_absolute_uri(image) for image in images],
        'url': url,
        'offers': {
            '@type': 'Offer',
            'url': url,
            'price': f'{item.price:.2f}',
            'priceCurrency': 'ZMW',
            'availability': f"https://schema.org/{'SoldOut' if item.is_sold else 'InStock'}",
        },
    }
    # Escaping "<" keeps a "</script>" typed into a description from ending the tag.
    return mark_safe(json.dumps({k: v for k, v in data.items() if v}).replace('<', '\\u003c'))


def detail(request, pk):
    item = get_object_or_404(Item.objects.select_related('category'), pk=pk)
    related_items = Item.objects.filter(
        category=item.category, is_sold=False
    ).exclude(pk=item.pk)[:4]

    photos = item.photos.all()

    return render(request, 'item/detail.html', {
        'item': item,
        'photos': photos,
        'structured_data': structured_data(request, item, photos),
        'reviews': storefront.reviews(),
        'related_items': related_items,
    })

@cache_control(public=True, max_age=86400)
def share_image(request, pk):
    """The piece's photo, name and price as one picture, for link previews."""
    item = get_object_or_404(Item, pk=pk)
    price = 'Sold out' if item.is_sold else f'ZMW {item.price:.2f}'
    return HttpResponse(images.share_card(item.image, item.name, price, sold=item.is_sold),
                        content_type='image/jpeg')


# Signup is open to anyone, so being logged in is not enough to sell here.
@login_required
@permission_required('item.add_item', raise_exception=True)
def new_item(request):
    if request.method == 'POST':
        form = ItemForm(request.POST, request.FILES)
        if form.is_valid():
            item = form.save(commit=False)
            item.created_by = request.user
            item.save()
            messages.success(request, f'"{item.name}" has been listed.')
            return redirect('item:detail', pk=item.id)
    else:
        form = ItemForm()
    return render(request, 'item/new_item.html',
                  {'form': form,
                   'title': 'Add New Item'
                   })

@login_required
def edit(request, pk):
    item = get_object_or_404(Item, pk=pk, created_by=request.user)

    if request.method == 'POST':
        form = ItemForm(request.POST, request.FILES, instance=item)
        if form.is_valid():
            form.save()
            messages.success(request, 'Changes saved.')
            return redirect('item:detail', pk=item.id)
    else:
        form = ItemForm(instance=item)

    return render(request, 'item/edit_item.html', {
        'form': form,
        'title': 'Edit Item',
        'item': item,
    })


@login_required
@require_POST
def delete(request, pk):
    item = get_object_or_404(Item, pk=pk, created_by=request.user)
    name = item.name
    item.delete()
    messages.success(request, f'"{name}" has been deleted.')

    return redirect('dashboard:index')
