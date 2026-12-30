// Build with the Windows 10.0.22621 SDK and x64 MSVC:
// cl /std:c++17 /EHsc /LD host_backdrop.cpp d2d1.lib dwmapi.lib CoreMessaging.lib windowsapp.lib
#include <windows.h>
#include <dwmapi.h>
#include <DispatcherQueue.h>
#include <d2d1.h>
#include <windows.graphics.interop.h>
#include <windows.ui.composition.interop.h>
#include <winrt/Windows.System.h>
#include <winrt/Windows.UI.Composition.Desktop.h>
#include <winrt/Windows.Graphics.h>
#include <memory>
using namespace winrt;
using namespace Windows::UI::Composition;

struct Geometry : implements<Geometry, Windows::Graphics::IGeometrySource2D, ABI::Windows::Graphics::IGeometrySource2DInterop> {
    com_ptr<ID2D1Geometry> value;
    explicit Geometry(com_ptr<ID2D1Geometry> geometry) : value(std::move(geometry)) {}
    HRESULT __stdcall GetGeometry(ID2D1Geometry** result) noexcept override {
        value.copy_to(result);
        return S_OK;
    }
    HRESULT __stdcall TryGetGeometryUsingFactory(ID2D1Factory*, ID2D1Geometry** result) noexcept override {
        *result = nullptr;
        return E_NOTIMPL;
    }
};

struct Backdrop {
    Compositor compositor{nullptr};
    Desktop::DesktopWindowTarget target{nullptr};
};

extern "C" __declspec(dllexport) HRESULT attach_host_backdrop(
    HWND window, float width, float height, const float* path, int size, void** instance) noexcept {
    auto existing = static_cast<Backdrop*>(*instance);
    try {
        constexpr DWORD hostBackdrop = 17;
        BOOL enabled = TRUE;
        check_hresult(DwmSetWindowAttribute(window, hostBackdrop, &enabled, sizeof(enabled)));
        static thread_local Windows::System::DispatcherQueueController queue{nullptr};
        if (!Windows::System::DispatcherQueue::GetForCurrentThread()) {
            DispatcherQueueOptions options{sizeof(options), DQTYPE_THREAD_CURRENT, DQTAT_COM_NONE};
            check_hresult(CreateDispatcherQueueController(options, reinterpret_cast<ABI::Windows::System::IDispatcherQueueController**>(put_abi(queue))));
        }
        auto owned = existing ? nullptr : std::make_unique<Backdrop>();
        auto result = existing ? existing : owned.get();
        if (!existing) {
            result->compositor = Compositor();
            auto interop = result->compositor.as<ABI::Windows::UI::Composition::Desktop::ICompositorDesktopInterop>();
            check_hresult(interop->CreateDesktopWindowTarget(window, FALSE,
                reinterpret_cast<ABI::Windows::UI::Composition::Desktop::IDesktopWindowTarget**>(put_abi(result->target))));
        }
        com_ptr<ID2D1Factory> factory;
        check_hresult(D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED, factory.put()));
        com_ptr<ID2D1PathGeometry> geometry;
        check_hresult(factory->CreatePathGeometry(geometry.put()));
        com_ptr<ID2D1GeometrySink> sink;
        check_hresult(geometry->Open(sink.put()));
        // QPainterPath exports a move, lines and cubic Bezier triples.
        sink->BeginFigure({path[1], path[2]}, D2D1_FIGURE_BEGIN_FILLED);
        for (int i = 1; i < size; ++i) {
            auto point = path + i * 3;
            if (point[0] == 2 && i + 2 < size) {
                sink->AddBezier({{point[1], point[2]}, {point[4], point[5]}, {point[7], point[8]}});
                i += 2;
            } else {
                sink->AddLine({point[1], point[2]});
            }
        }
        sink->EndFigure(D2D1_FIGURE_END_CLOSED);
        check_hresult(sink->Close());
        auto source = make<Geometry>(geometry.as<ID2D1Geometry>());
        auto compositor = result->compositor;
        auto clip = compositor.CreateGeometricClip(compositor.CreatePathGeometry(CompositionPath(source)));
        auto root = compositor.CreateContainerVisual();
        root.Size({width, height});
        root.Clip(clip);
        auto backdrop = compositor.CreateSpriteVisual();
        backdrop.Size({width, height});
        backdrop.Brush(compositor.CreateHostBackdropBrush());
        root.Children().InsertAtTop(backdrop);
        result->target.Root(root);
        if (owned) *instance = owned.release();
        return S_OK;
    } catch (...) {
        return to_hresult();
    }
}

extern "C" __declspec(dllexport) void detach_host_backdrop(void* instance) noexcept {
    if (auto backdrop = static_cast<Backdrop*>(instance)) {
        try { backdrop->target.Root(nullptr); } catch (...) {}
        delete backdrop;
    }
}
